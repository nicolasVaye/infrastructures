"""DCIM endpoints: sites, rooms, model catalog, racks, devices, attachments.

Read access = any authenticated user; writes = admin (see AGENTS.md §4bis —
the RBAC granularity per tenant arrives with the multi-tenant phase D).

Business rules enforced here:
- a racked device must fit its rack ([start, start+height_u-1] within the
  rack's U size, no overlap with another device);
- 'tenant' ownership requires owner_tenant_id (colocation convention anchor);
- models are cloned with the clone+modify pattern (POST .../clone);
- occupancy of a rack is derivable from its devices (GET /racks/{id}/occupancy).
"""

from __future__ import annotations

import asyncio
import base64

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, PendingRollbackError
from sqlalchemy.orm import selectinload

from app.core.db import (DeviceModelRecord, DeviceRecord, RackModelRecord,
                         RackRecord, RoomRecord, SiteRecord, AttachmentRecord,
                         StockRecord, as_utc, utcnow)
from app.core.geocode import geocode_address
from app.core.security import CurrentUser, DbSession, ElevatedAdmin
from app.events import notify_event
from app.services import record
from shared.enums import AuditAction
from shared.models.dcim import (
    AttachmentIn, AttachmentOut, DeviceCreate, DeviceModelCloneIn,
    DeviceModelCreate, DeviceModelOut, DeviceOut, DeviceUpdate,
    RackCreate, RackModelCloneIn, RackModelCreate, RackModelOut,
    RackModelUpdate, RackOccupancyOut, RackOccupancyU, RackOut, RackUpdate,
    DeviceModelUpdate,
    RoomCreate, RoomOut, RoomUpdate, SiteCreate, SiteOut, SiteUpdate,
    StockCreate, StockOut, StockUpdate,
)

router = APIRouter(prefix="/dcim", tags=["dcim"])


async def _notify(session, kind: str) -> None:
    """Emit 'dcim_changed' so a future Sites page can live-refresh (signal,
    not data — the SSE pattern of AGENTS.md §4)."""

    await notify_event(session, "dcim_changed", kind=kind)


async def _get_with_deleted(session, cls, obj_id: int):
    """Fetch one row INCLUDING soft-deleted ones (restore endpoints)."""
    return (await session.scalars(
        select(cls).where(cls.id == obj_id)
        .execution_options(include_deleted=True))).first()


def _soft_mark(records, ts=None) -> None:
    """Mark rows deleted with ONE shared timestamp, so a restore can
    bring back exactly the rows removed by the same DELETE batch."""
    ts = ts or utcnow()
    for r in records:
        r.deleted_at = ts


async def _check_stock_site(session, stock_id: int, rack_id: int) -> None:
    """Same-site rule: a device living in a named stock can only be racked
    in a room of the SAME SITE as the stock's room."""
    stock = await session.get(StockRecord, stock_id)
    if stock is None:
        raise HTTPException(404, "stock not found")
    rack = await session.get(RackRecord, rack_id)
    if rack is None:
        raise HTTPException(404, "rack not found")
    stock_site = (await session.scalars(
        select(RoomRecord.site_id).where(RoomRecord.id == stock.room_id))).first()
    rack_site = (await session.scalars(
        select(RoomRecord.site_id).where(RoomRecord.id == rack.room_id))).first()
    if stock_site != rack_site:
        raise HTTPException(
            422, "device is in a stock of another site — a room can only rack "
                 "devices from stocks of its own site")


def _check_ownership(owner_type: str, tenant_id: int | None) -> None:
    if owner_type == "tenant" and tenant_id is None:
        raise HTTPException(422, "tenant ownership requires owner_tenant_id")


# -- sites --------------------------------------------------------------------

@router.get("/sites", response_model=list[SiteOut])
async def list_sites(user: CurrentUser, session: DbSession) -> list[SiteRecord]:
    return list((await session.scalars(select(SiteRecord).order_by(SiteRecord.id))).all())


@router.post("/sites", response_model=SiteOut, status_code=201)
async def create_site(body: SiteCreate, user: ElevatedAdmin, session: DbSession) -> SiteRecord:
    site = SiteRecord(**body.model_dump())
    session.add(site)
    await session.flush()
    await record(session, AuditAction.DCIM_SITE_CREATED,
                 user_id=user.id, username=user.username, target=site.name)
    await _notify(session, "site")
    await session.commit()
    return site


@router.put("/sites/{site_id}", response_model=SiteOut)
async def update_site(site_id: int, body: SiteUpdate, user: ElevatedAdmin,
                      session: DbSession) -> SiteRecord:
    site = await session.get(SiteRecord, site_id)
    if site is None:
        raise HTTPException(404, "site not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(site, key, value)
    await record(session, AuditAction.DCIM_SITE_UPDATED,
                 user_id=user.id, username=user.username, target=site.name)
    await _notify(session, "site")
    await session.commit()
    return site


async def _unrack_devices_of(session, rack_ids: list[int]) -> int:
    """Devices of deleted racks go back to stock (the hardware still exists
    even when the rack does not) — same convention as a manual unrack."""
    if not rack_ids:
        return 0
    result = await session.execute(
        select(DeviceRecord).where(DeviceRecord.rack_id.in_(rack_ids)))
    devices = list(result.scalars().all())
    for device in devices:
        device.rack_id = None
        device.rack_position_start = None
        device.stock_id = None   # loose spare again (no stock named)
        device.status = "stock"
    return len(devices)


async def _delete_racks_of(session, room_ids: list[int], ts=None) -> int:
    """Soft-delete every rack of the given rooms, keeping their devices
    (unracked, back to loose stock)."""
    if not room_ids:
        return 0
    rack_ids = list((await session.scalars(
        select(RackRecord.id).where(RackRecord.room_id.in_(room_ids)))).all())
    await _unrack_devices_of(session, rack_ids)
    racks = list((await session.scalars(
        select(RackRecord).where(RackRecord.id.in_(rack_ids)))).all())
    _soft_mark(racks, ts)
    return len(rack_ids)


@router.delete("/sites/{site_id}", status_code=204)
async def delete_site(site_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    """Delete a site and its rooms/racks. Racked devices are kept (unracked,
    back to stock): the physical machines outlive the room they stood in."""
    site = await _get_with_deleted(session, SiteRecord, site_id)
    if site is None:
        raise HTTPException(404, "site not found")
    name = site.name
    ts = utcnow()
    room_ids = list((await session.scalars(
        select(RoomRecord.id).where(RoomRecord.site_id == site_id))).all())
    await _delete_racks_of(session, room_ids, ts=ts)
    rooms = list((await session.scalars(
        select(RoomRecord).where(RoomRecord.id.in_(room_ids)))).all())
    _soft_mark([site, *rooms], ts)
    await record(session, AuditAction.DCIM_SITE_DELETED,
                 user_id=user.id, username=user.username, target=name,
                 details=f"rooms removed: {len(room_ids)}")
    await _notify(session, "site")
    await session.commit()
    return Response(status_code=204)


# -- rooms --------------------------------------------------------------------

@router.get("/rooms", response_model=list[RoomOut])
async def list_rooms(user: CurrentUser, session: DbSession,
                     site_id: int | None = None) -> list[RoomRecord]:
    query = select(RoomRecord).order_by(RoomRecord.site_id, RoomRecord.id)
    if site_id is not None:
        query = query.where(RoomRecord.site_id == site_id)
    return list((await session.scalars(query)).all())


async def _geocode_room(room: RoomRecord, address_changed: bool,
                        coords_in_payload: bool = False) -> None:
    """A room with an address gets GPS coordinates from it (Nominatim, out
    of the event loop): every room that declares where it lives must be
    pinnable on the map — and when the ADDRESS is edited on a pinned room
    (v8.x: address wins over the previous pin), the room MOVES to the
    geocoded point. Coordinates present in the SAME payload (a map
    move sends lat/lon + the reverse-geocoded address together) always
    win: the pin drop is the authoritative position.
    Runs at creation and on update."""
    if coords_in_payload:
        return
    if not address_changed or not (room.address or '').strip():
        return
    coords = await asyncio.to_thread(geocode_address, room.address)
    if coords:
        room.latitude, room.longitude = coords


@router.post("/rooms", response_model=RoomOut, status_code=201)
async def create_room(body: RoomCreate, user: ElevatedAdmin, session: DbSession) -> RoomRecord:
    site = await session.get(SiteRecord, body.site_id)
    if site is None:
        raise HTTPException(404, "site not found")
    room = RoomRecord(**body.model_dump())
    await _geocode_room(
        room, address_changed=True,
        coords_in_payload=(body.latitude is not None
                           or body.longitude is not None))
    session.add(room)
    await session.flush()
    await record(session, AuditAction.DCIM_ROOM_CREATED,
                 user_id=user.id, username=user.username, target=room.name)
    await _notify(session, "room")
    await session.commit()
    return room


@router.put("/rooms/{room_id}", response_model=RoomOut)
async def update_room(room_id: int, body: RoomUpdate, user: ElevatedAdmin,
                      session: DbSession) -> RoomRecord:
    room = await session.get(RoomRecord, room_id)
    if room is None:
        raise HTTPException(404, "room not found")
    data = body.model_dump(exclude_unset=True,
                           exclude={"shift_placed_racks"})
    shift_flag = body.shift_placed_racks and (
        "width_m" in data or "length_m" in data)
    old_w, old_l = room.width_m, room.length_m
    old_address = room.address
    for key, value in data.items():
        setattr(room, key, value)
    # All-or-nothing: when a dimension key is in the payload, the room
    # must not end up PARTIALLY dimensioned (width set, height null) —
    # such a room has no valid 2D plan. Untouched legacy rows (all null)
    # stay editable field by field (map moves send only lat/lng).
    if any(k in data for k in ("width_m", "length_m", "height_m")):
        dims = (room.width_m, room.length_m, room.height_m)
        if any(d is not None for d in dims) and any(d is None for d in dims):
            raise HTTPException(
                422, "room dimensions are all-or-nothing: width_m, "
                     "length_m and height_m must be set together")
    # The address CHANGED (and no explicit coordinates in this payload):
    # the room moves to the geocoded point — an edited address re-pins
    # the room. A map move sends lat/lon too, so the pin wins there.
    address_changed = (
        "address" in data
        and (data["address"] or "").strip() != (old_address or "").strip())
    await _geocode_room(
        room, address_changed=address_changed,
        coords_in_payload=("latitude" in data or "longitude" in data))
    if shift_flag:
        # ORIGIN move (the plan's left/top edges): every placed rack
        # shifts by the room's own delta, ATOMICALLY with the resize —
        # validating BEFORE the shift would reject a perfectly legal
        # move (the backend check ran pre-shift once and the left/top
        # drag surfaced a raw 422 in the UI).
        dx = (float(room.width_m) - float(old_w)) \
            if "width_m" in data and old_w else 0.0
        dy = (float(room.length_m) - float(old_l)) \
            if "length_m" in data and old_l else 0.0
        racks = (await session.scalars(select(RackRecord).where(
            RackRecord.room_id == room.id,
            RackRecord.x_m.is_not(None),
            RackRecord.y_m.is_not(None)))).all()
        for r in racks:
            r.x_m = round(float(r.x_m) + dx, 3)
            r.y_m = round(float(r.y_m) + dy, 3)
    # A resize must keep every PLACED rack inside the room — the plan's
    # draggable edges CLAMP to this rule client-side and the dimensions
    # dialog pre-checks it, but the backend remains the AUTHORITY: the
    # dialog path once let a room shrink below its racks, leaving them
    # visually outside (a stale client skips every pre-check anyway).
    await _check_room_contains_racks(session, room)
    await record(session, AuditAction.DCIM_ROOM_UPDATED,
                 user_id=user.id, username=user.username, target=room.name)
    await _notify(session, "room")
    await session.commit()
    return room


async def _check_room_contains_racks(session, room: RoomRecord) -> None:
    """422 when the room's 2D footprint no longer contains a placed
    rack (footprint rotation-aware, same convention as
    _check_placement); the message names the offending rack and the
    minimum size."""
    if not room.width_m or not room.length_m:
        return
    racks = (await session.scalars(select(RackRecord).where(
        RackRecord.room_id == room.id,
        RackRecord.x_m.is_not(None),
        RackRecord.y_m.is_not(None)))).all()
    eps = 1e-6
    for r in racks:
        model = await session.get(RackModelRecord, r.rack_model_id)
        fw = (model.width_mm or 600) / 1000.0
        fd = (model.depth_mm or 1000) / 1000.0
        if (r.rotation or 0) in (90, 270):
            fw, fd = fd, fw
        x, y = float(r.x_m), float(r.y_m)
        if x + fw > float(room.width_m) + eps \
                or y + fd > float(room.length_m) + eps:
            raise HTTPException(
                422,
                f"Room '{room.name}' must be at least "
                f"{x + fw:.2f}m wide and "
                f"{y + fd:.2f}m long to contain rack "
                f"'{r.name}' - shrink it after moving the rack.")
        if x < -eps or y < -eps:
            # Origin moves (shift_placed_racks): the room's top-left is
            # (0,0) — a rack pushed past the origin is invalid geometry
            # too (the lower bound the frontend clamps the left/top
            # edges on).
            raise HTTPException(
                422,
                f"Room '{room.name}': rack '{r.name}' would fall "
                f"before the room's origin - move it first.")


@router.delete("/rooms/{room_id}", status_code=204)
async def delete_room(room_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    """Delete a room. FORBIDDEN while racks are placed in it — the
    operator must delete or move them first (the old behavior cascaded
    silently, unracking every device and losing their U positions)."""
    room = await session.get(RoomRecord, room_id)
    if room is None:
        raise HTTPException(404, "room not found")
    inside = (await session.scalars(
        select(RackRecord.id).where(RackRecord.room_id == room_id))).all()
    if inside:
        raise HTTPException(
            409, f"Room '{room.name}' still contains {len(inside)} "
                 "rack(s) — delete or move them first.")
    name = room.name
    racks = await _delete_racks_of(session, [room_id])
    room.deleted_at = utcnow()
    await record(session, AuditAction.DCIM_ROOM_DELETED,
                 user_id=user.id, username=user.username, target=name,
                 details=f"racks removed: {racks}")
    await _notify(session, "room")
    await session.commit()
    return Response(status_code=204)


# -- model catalog ------------------------------------------------------------

@router.get("/rack-models", response_model=list[RackModelOut])
async def list_rack_models(user: CurrentUser, session: DbSession) -> list[RackModelRecord]:
    return list((await session.scalars(select(RackModelRecord).order_by(RackModelRecord.id))).all())


@router.post("/rack-models", response_model=RackModelOut, status_code=201)
async def create_rack_model(body: RackModelCreate, user: ElevatedAdmin, session: DbSession) -> RackModelRecord:
    model = RackModelRecord(**body.model_dump())
    session.add(model)
    await session.flush()
    await record(session, AuditAction.DCIM_MODEL_CREATED,
                 user_id=user.id, username=user.username,
                 target=f"rack_model:{model.model_name}")
    await _notify(session, "rack_model")
    await session.commit()
    return model


@router.put("/rack-models/{model_id}", response_model=RackModelOut)
async def update_rack_model(model_id: int, body: RackModelUpdate, user: ElevatedAdmin,
                            session: DbSession) -> RackModelRecord:
    """Partial edit of a rack model. Changing u_size does not touch the racks
    that use it — the occupancy endpoint simply reflects the new value."""
    model = await session.get(RackModelRecord, model_id)
    if model is None:
        raise HTTPException(404, "rack model not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(model, key, value)
    await record(session, AuditAction.DCIM_MODEL_UPDATED,
                 user_id=user.id, username=user.username,
                 target=f"rack_model:{model.model_name}")
    await _notify(session, "rack_model")
    await session.commit()
    return model


@router.post("/rack-models/{model_id}/clone", response_model=RackModelOut, status_code=201)
async def clone_rack_model(model_id: int, body: RackModelCloneIn,
                           user: ElevatedAdmin, session: DbSession) -> RackModelRecord:
    """Clone + modify: copy every characteristic under a new model name."""
    source = await session.get(RackModelRecord, model_id)
    if source is None:
        raise HTTPException(404, "rack model not found")
    clone = RackModelRecord(
        brand=source.brand, model_name=body.model_name, u_size=source.u_size,
        width_mm=source.width_mm, depth_mm=source.depth_mm,
        power_feeds=source.power_feeds, door_lock=source.door_lock,
        specs=dict(source.specs) if source.specs else None,
    )
    session.add(clone)
    await session.flush()
    await record(session, AuditAction.DCIM_MODEL_CLONED,
                 user_id=user.id, username=user.username,
                 target=f"rack_model:{clone.model_name}",
                 details=f"cloned from #{source.id}")
    await _notify(session, "rack_model")
    await session.commit()
    return clone


@router.delete("/rack-models/{model_id}", status_code=204)
async def delete_rack_model(model_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    used = (await session.scalars(
        select(func.count()).select_from(RackRecord)
        .where(RackRecord.rack_model_id == model_id))).first() or 0
    if used:
        raise HTTPException(409, f"rack model still used by {used} rack(s)")
    model = await session.get(RackModelRecord, model_id)
    if model is None:
        raise HTTPException(404, "rack model not found")
    label = f"{model.brand} {model.model_name}"
    try:
        await session.delete(model)
        await record(session, AuditAction.DCIM_MODEL_DELETED,
                     user_id=user.id, username=user.username,
                     target=f"rack_model:{label}")
        await _notify(session, "rack_model")
        await session.commit()
    except (IntegrityError, PendingRollbackError):
        # Soft-deleted racks still hold the FK at the DB level (Postgres
        # enforces it, SQLite in tests does not): answer a clean 409
        # instead of a 500.
        await session.rollback()
        raise HTTPException(
            409, "rack model still referenced by deleted rack(s)")
    return Response(status_code=204)


@router.get("/device-models", response_model=list[DeviceModelOut])
async def list_device_models(user: CurrentUser, session: DbSession,
                             category: str | None = None) -> list[DeviceModelRecord]:
    query = select(DeviceModelRecord).order_by(DeviceModelRecord.id)
    if category:
        query = query.where(DeviceModelRecord.category == category)
    return list((await session.scalars(query)).all())


@router.post("/device-models", response_model=DeviceModelOut, status_code=201)
async def create_device_model(body: DeviceModelCreate, user: ElevatedAdmin,
                              session: DbSession) -> DeviceModelRecord:
    model = DeviceModelRecord(**body.model_dump())
    session.add(model)
    await session.flush()
    await record(session, AuditAction.DCIM_MODEL_CREATED,
                 user_id=user.id, username=user.username,
                 target=f"device_model:{model.model_name}")
    await _notify(session, "device_model")
    await session.commit()
    return model


@router.put("/device-models/{model_id}", response_model=DeviceModelOut)
async def update_device_model(model_id: int, body: DeviceModelUpdate,
                              user: ElevatedAdmin, session: DbSession) -> DeviceModelRecord:
    """Partial edit of a device model. height_u changes are NOT retroactive:
    already-racked devices keep their stored position; the placement check
    applies the new height on the next move (no mass re-placement by surprise)."""
    model = await session.get(DeviceModelRecord, model_id)
    if model is None:
        raise HTTPException(404, "device model not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(model, key, value)
    await record(session, AuditAction.DCIM_MODEL_UPDATED,
                 user_id=user.id, username=user.username,
                 target=f"device_model:{model.model_name}")
    await _notify(session, "device_model")
    await session.commit()
    return model


@router.post("/device-models/{model_id}/clone", response_model=DeviceModelOut, status_code=201)
async def clone_device_model(model_id: int, body: DeviceModelCloneIn,
                             user: ElevatedAdmin, session: DbSession) -> DeviceModelRecord:
    source = await session.get(DeviceModelRecord, model_id)
    if source is None:
        raise HTTPException(404, "device model not found")
    clone = DeviceModelRecord(
        category=source.category, brand=source.brand, model_name=body.model_name,
        height_u=source.height_u, width_mm=source.width_mm, depth_mm=source.depth_mm,
        power_supplies=source.power_supplies, psu_watts=source.psu_watts,
        specs=dict(source.specs) if source.specs else None,
    )
    session.add(clone)
    await session.flush()
    await record(session, AuditAction.DCIM_MODEL_CLONED,
                 user_id=user.id, username=user.username,
                 target=f"device_model:{clone.model_name}",
                 details=f"cloned from #{source.id}")
    await _notify(session, "device_model")
    await session.commit()
    return clone


@router.delete("/device-models/{model_id}", status_code=204)
async def delete_device_model(model_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    used = (await session.scalars(
        select(func.count()).select_from(DeviceRecord)
        .where(DeviceRecord.device_model_id == model_id))).first() or 0
    if used:
        raise HTTPException(409, f"device model still used by {used} device(s)")
    model = await session.get(DeviceModelRecord, model_id)
    if model is None:
        raise HTTPException(404, "device model not found")
    label = f"{model.brand} {model.model_name}"
    try:
        await session.delete(model)
        await record(session, AuditAction.DCIM_MODEL_DELETED,
                     user_id=user.id, username=user.username,
                     target=f"device_model:{label}")
        await _notify(session, "device_model")
        await session.commit()
    except (IntegrityError, PendingRollbackError):
        # Soft-deleted devices still hold the FK at the DB level (Postgres
        # enforces it, SQLite in tests does not): answer a clean 409
        # instead of a 500.
        await session.rollback()
        raise HTTPException(
            409, "device model still referenced by deleted device(s)")
    return Response(status_code=204)


# -- racks --------------------------------------------------------------------

@router.get("/racks", response_model=list[RackOut])
async def list_racks(user: CurrentUser, session: DbSession,
                     room_id: int | None = None) -> list[RackRecord]:
    query = select(RackRecord).options(selectinload(RackRecord.rack_model)).order_by(RackRecord.name)
    if room_id is not None:
        query = query.where(RackRecord.room_id == room_id)
    return list((await session.scalars(query)).all())


_ROTATIONS = (0, 90, 180, 270)


async def _check_placement(session, room: RoomRecord, model: RackModelRecord,
                           x_m: float | None, y_m: float | None,
                           rotation: int | None,
                           exclude_id: int | None = None) -> None:
    """A rack placed on the room's 2D plan must FIT the rectangular room
    and not OVERLAP another placed rack — same convention as the U-map:
    overflow -> 422, overlap -> 409. The footprint comes from the rack
    MODEL (width_mm/depth_mm), swapped for 90/270 rotations. Coordinates
    are meters from the room's top-left corner (x along width_m, y along
    length_m); x/y must be provided together; touching racks (rows) are
    allowed."""
    if rotation is not None and rotation not in _ROTATIONS:
        raise HTTPException(422, "rotation must be 0, 90, 180 or 270")
    if x_m is None and y_m is None:
        return  # unplaced rack, or a rotation change on an unplaced rack
    if x_m is None or y_m is None:
        raise HTTPException(422, "x_m and y_m must be provided together")
    if room.width_m is None or room.length_m is None:
        raise HTTPException(422, "room has no dimensions (width_m/length_m)")
    fw = (model.width_mm or 600) / 1000.0
    fd = (model.depth_mm or 1000) / 1000.0
    rot = rotation or 0
    if rot in (90, 270):
        fw, fd = fd, fw
    x, y = round(float(x_m), 3), round(float(y_m), 3)
    if x < 0 or y < 0 \
            or x + fw > round(room.width_m, 3) + 1e-6 \
            or y + fd > round(room.length_m, 3) + 1e-6:
        raise HTTPException(422, "rack does not fit the room")
    eps = 1e-6
    placed = await session.execute(
        select(RackRecord).options(selectinload(RackRecord.rack_model))
        .where(RackRecord.room_id == room.id))
    for other in placed.scalars():
        if exclude_id is not None and other.id == exclude_id:
            continue
        if other.x_m is None or other.y_m is None:
            continue
        ofw = (other.rack_model.width_mm or 600) / 1000.0
        ofd = (other.rack_model.depth_mm or 1000) / 1000.0
        if (other.rotation or 0) in (90, 270):
            ofw, ofd = ofd, ofw
        ox, oy = round(other.x_m, 3), round(other.y_m, 3)
        if (x + fw > ox + eps and ox + ofw > x + eps
                and y + fd > oy + eps and oy + ofd > y + eps):
            raise HTTPException(409, f"rack overlaps '{other.name}'")


@router.post("/racks", response_model=RackOut, status_code=201)
async def create_rack(body: RackCreate, user: ElevatedAdmin, session: DbSession) -> RackRecord:
    model = await session.get(RackModelRecord, body.rack_model_id)
    if model is None:
        raise HTTPException(404, "rack model not found")
    room = await session.get(RoomRecord, body.room_id)
    if room is None:
        raise HTTPException(404, "room not found")
    _check_ownership(body.owner_type, body.owner_tenant_id)
    if body.x_m is not None or body.y_m is not None or body.rotation is not None:
        await _check_placement(session, room, model, body.x_m, body.y_m,
                               body.rotation)
    rack = RackRecord(**body.model_dump())
    # RackOut.u_size reads rack.rack_model: on a freshly created record the
    # relationship is NOT loaded (lazy="joined" only applies to queries) and
    # the response serializer (a threadpool) would lazy-load it outside the
    # async context -> MissingGreenlet. Attach the model we already loaded.
    rack.rack_model = model
    session.add(rack)
    await session.flush()
    await record(session, AuditAction.DCIM_RACK_CREATED,
                 user_id=user.id, username=user.username, target=rack.name)
    await _notify(session, "rack")
    await session.commit()
    return rack


async def _get_rack(session, rack_id: int, with_devices: bool = False) -> RackRecord:
    query = select(RackRecord).where(RackRecord.id == rack_id)
    if with_devices:
        query = query.options(
            selectinload(RackRecord.rack_model),
            selectinload(RackRecord.devices).selectinload(DeviceRecord.device_model),
        )
    else:
        query = query.options(selectinload(RackRecord.rack_model))
    rack = (await session.scalars(query)).first()
    if rack is None:
        raise HTTPException(404, "rack not found")
    return rack


@router.get("/racks/{rack_id}", response_model=RackOut)
async def get_rack(rack_id: int, user: CurrentUser, session: DbSession) -> RackRecord:
    return await _get_rack(session, rack_id)


@router.patch("/racks/{rack_id}", response_model=RackOut)
async def update_rack(rack_id: int, body: RackUpdate, user: ElevatedAdmin,
                      session: DbSession) -> RackRecord:
    rack = await _get_rack(session, rack_id)
    data = body.model_dump(exclude_unset=True)
    if "owner_type" in data:
        _check_ownership(data["owner_type"], data.get("owner_tenant_id", rack.owner_tenant_id))
    if "x_m" in data or "y_m" in data or "rotation" in data:
        room = await session.get(RoomRecord, rack.room_id)
        await _check_placement(
            session, room, rack.rack_model,
            data.get("x_m", rack.x_m), data.get("y_m", rack.y_m),
            data.get("rotation", rack.rotation), exclude_id=rack.id)
    for key, value in data.items():
        setattr(rack, key, value)
    await record(session, AuditAction.DCIM_RACK_UPDATED,
                 user_id=user.id, username=user.username, target=rack.name)
    await _notify(session, "rack")
    await session.commit()
    return rack


@router.delete("/racks/{rack_id}", status_code=204)
async def delete_rack(rack_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    """Delete a rack. FORBIDDEN while devices are racked in it: the old
    behavior silently un-racked them and lost their U positions — the
    operator must move them to stock or another rack first."""
    rack = await _get_rack(session, rack_id, with_devices=True)
    if rack.devices:
        raise HTTPException(
            409,
            detail=f"Rack '{rack.name}' still contains "
                   f"{len(rack.devices)} device(s) — move them to stock "
                   "or another rack first.")
    name = rack.name
    kept = await _unrack_devices_of(session, [rack_id])
    rack.deleted_at = utcnow()
    await record(session, AuditAction.DCIM_RACK_DELETED,
                 user_id=user.id, username=user.username, target=name,
                 details=f"devices kept (unracked): {kept}")
    await _notify(session, "rack")
    await session.commit()
    return Response(status_code=204)


@router.get("/racks/{rack_id}/occupancy", response_model=RackOccupancyOut)
async def rack_occupancy(rack_id: int, user: CurrentUser, session: DbSession) -> RackOccupancyOut:
    """Occupied U ranges of a rack — the basis for the future visual rack map."""
    rack = await _get_rack(session, rack_id, with_devices=True)
    occupied = [
        RackOccupancyU(device_id=d.id, hostname=d.hostname,
                       start=d.rack_position_start, end=d.rack_position_start + d.height_u - 1)
        for d in rack.devices
        if d.rack_position_start is not None
    ]
    occupied.sort(key=lambda u: u.start)
    return RackOccupancyOut(rack_id=rack.id, u_size=rack.u_size, occupied=occupied)


# -- devices ------------------------------------------------------------------

async def _validate_placement(session, device_id: int | None, model_id: int,
                              rack_id: int, start: int) -> None:
    """Reject out-of-bounds and overlapping placements (full-range U check)."""
    rack = (await session.scalars(
        select(RackRecord).options(selectinload(RackRecord.rack_model))
        .where(RackRecord.id == rack_id)
    )).first()
    if rack is None:
        raise HTTPException(404, "rack not found")
    model = await session.get(DeviceModelRecord, model_id)
    end = start + model.height_u - 1
    if end > rack.u_size:
        raise HTTPException(422, f"device does not fit: U{start}-{end} exceeds rack size ({rack.u_size}U)")
    query = select(DeviceRecord).where(
        DeviceRecord.rack_id == rack_id, DeviceRecord.rack_position_start.is_not(None),
    )
    for other in (await session.scalars(query)).all():
        if device_id is not None and other.id == device_id:
            continue
        other_model = await session.get(DeviceModelRecord, other.device_model_id)
        other_end = other.rack_position_start + other_model.height_u - 1
        if start <= other_end and other.rack_position_start <= end:
            raise HTTPException(
                409, f"U overlap with device #{other.id} "
                     f"(U{other.rack_position_start}-{other_end})")


@router.get("/devices", response_model=list[DeviceOut])
async def list_devices(user: CurrentUser, session: DbSession,
                       rack_id: int | None = None, hostname: str | None = None) -> list[DeviceRecord]:
    query = select(DeviceRecord).options(selectinload(DeviceRecord.device_model)).order_by(DeviceRecord.id)
    if rack_id is not None:
        query = query.where(DeviceRecord.rack_id == rack_id)
    if hostname:
        query = query.where(DeviceRecord.hostname.ilike(f"%{hostname}%"))
    return list((await session.scalars(query)).all())


@router.get("/stocks", response_model=list[StockOut])
async def list_stocks(user: CurrentUser, session: DbSession,
                      room_id: int | None = None) -> list[StockOut]:
    q = select(StockRecord).order_by(StockRecord.name)
    if room_id is not None:
        q = q.where(StockRecord.room_id == room_id)
    stocks = list((await session.scalars(q)).all())
    counts = dict((await session.execute(
        select(DeviceRecord.stock_id, func.count())
        .where(DeviceRecord.stock_id.is_not(None))
        .group_by(DeviceRecord.stock_id))).all())
    return [StockOut(id=s.id, room_id=s.room_id, name=s.name,
                     device_count=counts.get(s.id, 0)) for s in stocks]


@router.post("/stocks", response_model=StockOut, status_code=201)
async def create_stock(body: StockCreate, user: ElevatedAdmin,
                       session: DbSession) -> StockOut:
    if await session.get(RoomRecord, body.room_id) is None:
        raise HTTPException(404, "room not found")
    if (await session.scalars(
            select(StockRecord).where(StockRecord.room_id == body.room_id,
                                      StockRecord.name == body.name))).first():
        raise HTTPException(409, f"stock '{body.name}' already exists in this room")
    stock = StockRecord(room_id=body.room_id, name=body.name)
    session.add(stock)
    await session.flush()
    await record(session, AuditAction.DCIM_STOCK_CREATED,
                 user_id=user.id, username=user.username, target=stock.name)
    await _notify(session, "stock")
    await session.commit()
    return StockOut(id=stock.id, room_id=stock.room_id, name=stock.name,
                    device_count=0)


@router.patch("/stocks/{stock_id}", response_model=StockOut)
async def update_stock(stock_id: int, body: StockUpdate, user: ElevatedAdmin,
                       session: DbSession) -> StockOut:
    stock = await session.get(StockRecord, stock_id)
    if stock is None:
        raise HTTPException(404, "stock not found")
    data = body.model_dump(exclude_unset=True)
    if "name" in data and data["name"] != stock.name:
        if (await session.scalars(
                select(StockRecord).where(StockRecord.room_id == stock.room_id,
                                          StockRecord.name == data["name"]))).first():
            raise HTTPException(409, f"stock '{data['name']}' already exists in this room")
        stock.name = data["name"]
    count = (await session.scalars(
        select(func.count()).select_from(DeviceRecord)
        .where(DeviceRecord.stock_id == stock.id))).first() or 0
    await record(session, AuditAction.DCIM_STOCK_UPDATED,
                 user_id=user.id, username=user.username, target=stock.name)
    await _notify(session, "stock")
    await session.commit()
    return StockOut(id=stock.id, room_id=stock.room_id, name=stock.name,
                    device_count=count)


@router.delete("/stocks/{stock_id}", status_code=204)
async def delete_stock(stock_id: int, user: ElevatedAdmin,
                       session: DbSession) -> Response:
    """Delete a stock: its devices become loose spares (stock_id NULL,
    status 'stock') — the hardware still exists."""
    stock = await session.get(StockRecord, stock_id)
    if stock is None:
        raise HTTPException(404, "stock not found")
    name = stock.name
    result = await session.execute(
        select(DeviceRecord).where(DeviceRecord.stock_id == stock_id))
    for device in result.scalars():
        device.stock_id = None
        device.status = "stock"
    stock.deleted_at = utcnow()
    await record(session, AuditAction.DCIM_STOCK_DELETED,
                 user_id=user.id, username=user.username, target=name)
    await _notify(session, "stock")
    await session.commit()
    return Response(status_code=204)


@router.post("/devices", response_model=DeviceOut, status_code=201)
async def create_device(body: DeviceCreate, user: ElevatedAdmin, session: DbSession) -> DeviceRecord:
    model = await session.get(DeviceModelRecord, body.device_model_id)
    if model is None:
        raise HTTPException(404, "device model not found")
    _check_ownership(body.owner_type, body.owner_tenant_id)
    if body.rack_id is not None:
        if body.rack_position_start is None:
            raise HTTPException(422, "rack_position_start required when racked")
        await _validate_placement(session, None, body.device_model_id,
                                  body.rack_id, body.rack_position_start)
        if body.stock_id is not None:
            # same-site rule, then racking wins: the device leaves its stock
            await _check_stock_site(session, body.stock_id, body.rack_id)
    elif body.stock_id is not None:
        if await session.get(StockRecord, body.stock_id) is None:
            raise HTTPException(404, "stock not found")
        if body.status == "active":
            body.status = "stock"
    payload = body.model_dump()
    if body.rack_id is not None:
        payload["stock_id"] = None   # a racked device is not in a stock
    device = DeviceRecord(**payload)
    # DeviceOut.height_u reads device.device_model: attach the model we
    # already loaded, else the response serializer lazy-loads it outside
    # the async context (MissingGreenlet) — same as create_rack.
    device.device_model = model
    session.add(device)
    await session.flush()
    await record(session, AuditAction.DCIM_DEVICE_CREATED,
                 user_id=user.id, username=user.username,
                 target=device.hostname or device.serial or f"device:{device.id}")
    await _notify(session, "device")
    await session.commit()
    return device


@router.get("/devices/{device_id}", response_model=DeviceOut)
async def get_device(device_id: int, user: CurrentUser, session: DbSession) -> DeviceRecord:
    device = (await session.scalars(
        select(DeviceRecord).options(selectinload(DeviceRecord.device_model))
        .where(DeviceRecord.id == device_id)
    )).first()
    if device is None:
        raise HTTPException(404, "device not found")
    return device


@router.patch("/devices/{device_id}", response_model=DeviceOut)
async def update_device(device_id: int, body: DeviceUpdate, user: ElevatedAdmin,
                        session: DbSession) -> DeviceRecord:
    device = (await session.scalars(
        select(DeviceRecord).options(selectinload(DeviceRecord.device_model))
        .where(DeviceRecord.id == device_id)
    )).first()
    if device is None:
        raise HTTPException(404, "device not found")
    data = body.model_dump(exclude_unset=True)
    if "owner_type" in data:
        _check_ownership(data["owner_type"], data.get("owner_tenant_id", device.owner_tenant_id))
    rack_id = data.get("rack_id", device.rack_id)
    start = data.get("rack_position_start", device.rack_position_start)
    if rack_id is not None:
        if start is None:
            raise HTTPException(422, "rack_position_start required when racked")
        await _validate_placement(session, device.id, device.device_model_id, rack_id, start)
        src_stock = data.get("stock_id", device.stock_id)
        if src_stock is not None:
            # same-site rule before racking a device that lives in a stock
            await _check_stock_site(session, src_stock, rack_id)
        data["stock_id"] = None     # racking removes the device from its stock
    elif "stock_id" in data:
        if data["stock_id"] is not None:
            if await session.get(StockRecord, data["stock_id"]) is None:
                raise HTTPException(404, "stock not found")
            if device.rack_id is not None:
                # unracking into a stock: the stock must be in the same site
                # as the rack the device is leaving
                await _check_stock_site(session, data["stock_id"], device.rack_id)
            if data.get("status", device.status) == "active":
                data["status"] = "stock"
        # explicit stock_id=None: the device leaves its stock and becomes
        # a loose spare (exclude_unset makes this branch client-driven)
    for key, value in data.items():
        setattr(device, key, value)
    await record(session, AuditAction.DCIM_DEVICE_UPDATED,
                 user_id=user.id, username=user.username,
                 target=device.hostname or device.serial or f"device:{device.id}")
    await _notify(session, "device")
    await session.commit()
    return device


@router.delete("/devices/{device_id}", status_code=204)
async def delete_device(device_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    device = (await session.scalars(
        select(DeviceRecord).where(DeviceRecord.id == device_id)
    )).first()
    if device is None:
        raise HTTPException(404, "device not found")
    label = device.hostname or device.serial or f"device:{device.id}"
    device.deleted_at = utcnow()
    await record(session, AuditAction.DCIM_DEVICE_DELETED,
                 user_id=user.id, username=user.username, target=label)
    await _notify(session, "device")
    await session.commit()
    return Response(status_code=204)


# -- restore (Ctrl+Z undo of a soft delete) ------------------------------------
# POST /dcim/<kind>s/<id>/restore clears deleted_at. For site/room the rows
# soft-deleted in the SAME batch (same deleted_at timestamp) come back too.

async def _restore_one(session, cls, obj_id: int, kind: str):
    obj = await _get_with_deleted(session, cls, obj_id)
    if obj is None:
        raise HTTPException(404, f"{kind} not found")
    if obj.deleted_at is None:
        return None  # already alive: idempotent
    ts = as_utc(obj.deleted_at)
    obj.deleted_at = None
    return obj, ts


@router.post("/sites/{site_id}/restore", status_code=204)
async def restore_site(site_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    got = await _restore_one(session, SiteRecord, site_id, "site")
    if got is None:
        return Response(status_code=204)
    site, ts = got
    rooms = list((await session.scalars(
        select(RoomRecord).where(RoomRecord.site_id == site_id)
        .execution_options(include_deleted=True))).all())
    room_ids = []
    for r in rooms:
        if r.deleted_at is not None and as_utc(r.deleted_at) == ts:
            r.deleted_at = None
            room_ids.append(r.id)
    if room_ids:
        racks = list((await session.scalars(
            select(RackRecord).where(RackRecord.room_id.in_(room_ids))
            .execution_options(include_deleted=True))).all())
        for r in racks:
            if r.deleted_at is not None and as_utc(r.deleted_at) == ts:
                r.deleted_at = None
    await record(session, AuditAction.DCIM_SITE_RESTORED,
                 user_id=user.id, username=user.username, target=site.name)
    await _notify(session, "site")
    await session.commit()
    return Response(status_code=204)


@router.post("/rooms/{room_id}/restore", status_code=204)
async def restore_room(room_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    got = await _restore_one(session, RoomRecord, room_id, "room")
    if got is None:
        return Response(status_code=204)
    room, ts = got
    racks = list((await session.scalars(
        select(RackRecord).where(RackRecord.room_id == room_id)
        .execution_options(include_deleted=True))).all())
    for r in racks:
        if r.deleted_at is not None and as_utc(r.deleted_at) == ts:
            r.deleted_at = None
    await record(session, AuditAction.DCIM_ROOM_RESTORED,
                 user_id=user.id, username=user.username, target=room.name)
    await _notify(session, "room")
    await session.commit()
    return Response(status_code=204)


@router.post("/racks/{rack_id}/restore", status_code=204)
async def restore_rack(rack_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    got = await _restore_one(session, RackRecord, rack_id, "rack")
    if got is None:
        return Response(status_code=204)
    rack, _ts = got
    await record(session, AuditAction.DCIM_RACK_RESTORED,
                 user_id=user.id, username=user.username, target=rack.name)
    await _notify(session, "rack")
    await session.commit()
    return Response(status_code=204)


@router.post("/devices/{device_id}/restore", status_code=204)
async def restore_device(device_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    got = await _restore_one(session, DeviceRecord, device_id, "device")
    if got is None:
        return Response(status_code=204)
    device, _ts = got
    await record(session, AuditAction.DCIM_DEVICE_RESTORED,
                 user_id=user.id, username=user.username,
                 target=device.hostname or device.serial or f"device:{device.id}")
    await _notify(session, "device")
    await session.commit()
    return Response(status_code=204)


@router.post("/stocks/{stock_id}/restore", status_code=204)
async def restore_stock(stock_id: int, user: ElevatedAdmin, session: DbSession) -> Response:
    got = await _restore_one(session, StockRecord, stock_id, "stock")
    if got is None:
        return Response(status_code=204)
    stock, _ts = got
    await record(session, AuditAction.DCIM_STOCK_RESTORED,
                 user_id=user.id, username=user.username, target=stock.name)
    await _notify(session, "stock")
    await session.commit()
    return Response(status_code=204)


# -- attachments ---------------------------------------------------------------

_MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # 5 MB decoded


@router.get("/attachments", response_model=list[AttachmentOut])
async def list_attachments(entity_type: str, entity_id: int, user: CurrentUser,
                          session: DbSession) -> list[AttachmentRecord]:
    """Metadata only (no base64 payload) for the documents of one entity."""
    query = select(AttachmentRecord).where(
        AttachmentRecord.entity_type == entity_type,
        AttachmentRecord.entity_id == entity_id,
    ).order_by(AttachmentRecord.id)
    return list((await session.scalars(query)).all())


@router.post("/attachments", response_model=AttachmentOut, status_code=201)
async def create_attachment(body: AttachmentIn, user: ElevatedAdmin,
                            session: DbSession) -> AttachmentRecord:
    try:
        raw = base64.b64decode(body.data, validate=True)
    except Exception:
        raise HTTPException(422, "attachment data is not valid base64") from None
    if len(raw) > _MAX_ATTACHMENT_BYTES:
        raise HTTPException(413, "attachment too large (max 5 MB)")
    attachment = AttachmentRecord(**body.model_dump())
    session.add(attachment)
    await session.flush()
    await record(session, AuditAction.DCIM_ATTACHMENT_ADDED,
                 user_id=user.id, username=user.username,
                 target=f"{body.entity_type}:{body.entity_id}", details=body.filename)
    await _notify(session, "attachment")
    await session.commit()
    return attachment


@router.delete("/attachments/{attachment_id}", status_code=204)
async def delete_attachment(attachment_id: int, user: ElevatedAdmin,
                           session: DbSession) -> Response:
    attachment = await session.get(AttachmentRecord, attachment_id)
    if attachment is None:
        raise HTTPException(404, "attachment not found")
    await session.delete(attachment)
    await record(session, AuditAction.DCIM_ATTACHMENT_DELETED,
                 user_id=user.id, username=user.username,
                 target=f"{attachment.entity_type}:{attachment.entity_id}",
                 details=attachment.filename)
    await _notify(session, "attachment")
    await session.commit()
    return Response(status_code=204)


@router.get("/attachments/{attachment_id}/download")
async def download_attachment(attachment_id: int, user: CurrentUser, session: DbSession):
    from fastapi import Response
    attachment = await session.get(AttachmentRecord, attachment_id)
    if attachment is None:
        raise HTTPException(404, "attachment not found")
    data = base64.b64decode(attachment.data)
    return Response(content=data, media_type=attachment.mime or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{attachment.filename}"'})

