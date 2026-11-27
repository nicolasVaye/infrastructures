"""DCIM DTOs: sites, rooms, rack/device models, racks, devices, attachments."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


# -- sites & rooms ------------------------------------------------------------

class SiteCreate(BaseModel):
    """A site is a pure logical grouping: name only, no address and no
    GPS (the rooms carry both — v8.24). Extra fields are FORBIDDEN: a
    stale client still sending site coordinates fails loudly instead of
    silently dropping them."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=1, max_length=128)


class SiteUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: str | None = Field(default=None, min_length=1, max_length=128)


class SiteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime


class RoomCreate(BaseModel):
    site_id: int
    name: str = Field(min_length=1, max_length=128)
    kind: str = Field(default="room", pattern="^(room|datacenter)$")
    # Physical address of the room (moved from sites, v8.24).
    address: str | None = Field(default=None, max_length=255)
    latitude: float | None = None
    longitude: float | None = None
    # Rectangular footprint (meters) for the 2D room plan — REQUIRED at
    # creation: a room without dimensions cannot host positioned racks
    # (the /dcim/racks 2D plan is drawn from them). RoomUpdate keeps them
    # optional so legacy rows can still be edited field by field.
    width_m: float = Field(gt=0)
    length_m: float = Field(gt=0)
    height_m: float = Field(gt=0)


class RoomUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    kind: str | None = Field(default=None, pattern="^(room|datacenter)$")
    address: str | None = Field(default=None, max_length=255)
    latitude: float | None = None
    longitude: float | None = None
    width_m: float | None = Field(default=None, gt=0)
    length_m: float | None = Field(default=None, gt=0)
    height_m: float | None = Field(default=None, gt=0)
    # ORIGIN-move directive (the plan's LEFT/TOP edges): shift every
    # placed rack by the same delta as the room's own origin IN THE
    # SAME TRANSACTION, so the contains-racks validation runs on the
    # SHIFTED geometry. An operational flag, never persisted (the
    # update endpoint applies it via setattr-exclude, so it must not
    # collide with a RoomRecord column).
    shift_placed_racks: bool = False

    @model_validator(mode="after")
    def _dimensions_not_null(self) -> "RoomUpdate":
        # Room dimensions are MANDATORY (RoomCreate enforces them): an
        # update must never explicitly clear one — the frontend dialogs
        # always send all three keys, so an empty field arrives as null
        # and used to silently strip the dimension (the "salle verte"
        # bug: width+length saved, height wiped to NULL).
        for f in ("width_m", "length_m", "height_m"):
            if f in self.model_fields_set and getattr(self, f) is None:
                raise ValueError(
                    f"{f}: room dimensions are mandatory and cannot be null")
        return self


class RoomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    site_id: int
    name: str
    kind: str
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    width_m: float | None = None
    length_m: float | None = None
    height_m: float | None = None
    created_at: datetime


# -- model catalog -----------------------------------------------------------

class RackModelCreate(BaseModel):
    brand: str = Field(min_length=1, max_length=64)
    model_name: str = Field(min_length=1, max_length=128)
    u_size: int = Field(gt=0, le=60)
    width_mm: int | None = None
    depth_mm: int | None = None
    power_feeds: int | None = None
    door_lock: bool | None = None
    specs: dict | None = None


class RackModelOut(RackModelCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime


class DeviceModelCreate(BaseModel):
    category: str = Field(pattern="^(server|switch|storage|patchpanel|router|other)$")
    brand: str = Field(min_length=1, max_length=64)
    model_name: str = Field(min_length=1, max_length=128)
    height_u: int = Field(default=1, gt=0, le=60)
    width_mm: int | None = None
    depth_mm: int | None = None
    power_supplies: int | None = None
    psu_watts: int | None = None
    specs: dict | None = None


class DeviceModelOut(DeviceModelCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime


class RackModelUpdate(BaseModel):
    """Partial edit of a rack model (used racks keep their identity)."""

    brand: str | None = Field(default=None, min_length=1, max_length=64)
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    u_size: int | None = Field(default=None, gt=0, le=60)
    width_mm: int | None = None
    depth_mm: int | None = None
    power_feeds: int | None = None
    door_lock: bool | None = None
    specs: dict | None = None


class DeviceModelUpdate(BaseModel):
    category: str | None = Field(default=None, pattern="^(server|switch|storage|patchpanel|router|other)$")
    brand: str | None = Field(default=None, min_length=1, max_length=64)
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    height_u: int | None = Field(default=None, gt=0, le=60)
    width_mm: int | None = None
    depth_mm: int | None = None
    power_supplies: int | None = None
    psu_watts: int | None = None
    specs: dict | None = None


class RackModelCloneIn(BaseModel):
    """Clone a rack model and override some fields (clone + modify pattern)."""

    model_name: str = Field(min_length=1, max_length=128)


class DeviceModelCloneIn(BaseModel):
    model_name: str = Field(min_length=1, max_length=128)


# -- racks & devices ---------------------------------------------------------

class RackCreate(BaseModel):
    room_id: int
    rack_model_id: int
    name: str = Field(min_length=1, max_length=128)
    owner_type: str = Field(default="operator", pattern="^(operator|tenant)$")
    owner_tenant_id: int | None = None
    status: str = Field(default="active", pattern="^(active|reserved|decommissioned|zrr)$")
    acquisition_cost: float | None = None
    # Position on the room's 2D plan (meters, top-left corner); x and y
    # must be provided together. rotation: 0 | 90 | 180 | 270.
    x_m: float | None = Field(default=None, ge=0)
    y_m: float | None = Field(default=None, ge=0)
    rotation: int | None = None


class RackUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    owner_type: str | None = Field(default=None, pattern="^(operator|tenant)$")
    owner_tenant_id: int | None = None
    status: str | None = Field(default=None, pattern="^(active|reserved|decommissioned|zrr)$")
    acquisition_cost: float | None = None
    x_m: float | None = Field(default=None, ge=0)
    y_m: float | None = Field(default=None, ge=0)
    rotation: int | None = None


class RackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_id: int
    rack_model_id: int
    name: str
    owner_type: str
    owner_tenant_id: int | None = None
    status: str
    acquisition_cost: float | None = None
    x_m: float | None = None
    y_m: float | None = None
    rotation: int | None = None
    u_size: int
    created_at: datetime


class RackOccupancyU(BaseModel):
    """One occupied U range inside a rack."""

    device_id: int
    hostname: str | None = None
    start: int  # bottom U, 1-based
    end: int  # top U, inclusive


class RackOccupancyOut(BaseModel):
    rack_id: int
    u_size: int
    occupied: list[RackOccupancyU]


class StockCreate(BaseModel):
    room_id: int
    name: str = Field(min_length=1, max_length=128)


class StockUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)


class StockOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_id: int
    name: str
    device_count: int = 0


class DeviceCreate(BaseModel):
    device_model_id: int
    serial: str | None = Field(default=None, max_length=128)
    hostname: str | None = Field(default=None, max_length=255)
    rack_id: int | None = None
    rack_position_start: int | None = Field(default=None, ge=1, le=60)
    stock_id: int | None = None
    owner_type: str = Field(default="operator", pattern="^(operator|tenant)$")
    owner_tenant_id: int | None = None
    status: str = Field(default="active", pattern="^(active|stock|maintenance|decommissioned)$")
    acquisition_cost: float | None = None
    specs: dict | None = None


class DeviceUpdate(BaseModel):
    serial: str | None = Field(default=None, max_length=128)
    hostname: str | None = Field(default=None, max_length=255)
    rack_id: int | None = None
    rack_position_start: int | None = Field(default=None, ge=1, le=60)
    stock_id: int | None = None
    owner_type: str | None = Field(default=None, pattern="^(operator|tenant)$")
    owner_tenant_id: int | None = None
    status: str | None = Field(default=None, pattern="^(active|stock|maintenance|decommissioned)$")
    acquisition_cost: float | None = None
    specs: dict | None = None


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_model_id: int
    serial: str | None = None
    hostname: str | None = None
    rack_id: int | None = None
    rack_position_start: int | None = None
    stock_id: int | None = None
    owner_type: str
    owner_tenant_id: int | None = None
    status: str
    acquisition_cost: float | None = None
    specs: dict | None = None
    height_u: int
    created_at: datetime
    # Denormalized from device_model so list endpoints that selectinload
    # the relation can spare callers a second request for the model catalog.
    brand: str | None = None
    model_name: str | None = None
    category: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _denorm_model(cls, v):
        if isinstance(v, dict):
            return v
        # Only read the relationship when it is ALREADY loaded (present in
        # the instance dict) — touching it otherwise would lazy-load outside
        # the async context (MissingGreenlet).
        dm = v.__dict__.get("device_model")
        if dm is not None:
            d = dict(v.__dict__)
            d.update(brand=dm.brand, model_name=dm.model_name,
                     category=dm.category)
            # height_u is a property on the record (reads the model), not an
            # instance attribute — a plain __dict__ copy would drop it.
            d.setdefault("height_u", dm.height_u)
            return d
        return v


# -- attachments --------------------------------------------------------------

class AttachmentIn(BaseModel):
    entity_type: str = Field(pattern="^(rack|device|site|room|rack_model|device_model)$")
    entity_id: int
    # quote | po | maintenance | invoice | image_front | image_rear
    kind: str = Field(pattern="^(quote|po|maintenance|invoice|image_front|image_rear)$")
    filename: str = Field(min_length=1, max_length=255)
    mime: str | None = Field(default=None, max_length=128)
    data: str  # base64


class AttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    entity_type: str
    entity_id: int
    kind: str
    filename: str
    mime: str | None = None
    created_at: datetime
