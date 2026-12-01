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
    category: str = Field(pattern="^(server|switch|storage|patchpanel|router|pdu|other)$")
    brand: str = Field(min_length=1, max_length=64)
    model_name: str = Field(min_length=1, max_length=128)
    height_u: int = Field(default=1, gt=0, le=60)
    width_mm: int | None = None
    depth_mm: int | None = None
    power_supplies: int | None = None
    psu_watts: int | None = None
    # PDU models only: number of outlets (sockets) on the unit — the
    # graphical rear view draws one clickable dot per outlet.
    outlet_count: int | None = Field(default=None, ge=0, le=64)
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
    category: str | None = Field(default=None, pattern="^(server|switch|storage|patchpanel|router|pdu|other)$")
    brand: str | None = Field(default=None, min_length=1, max_length=64)
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    height_u: int | None = Field(default=None, gt=0, le=60)
    width_mm: int | None = None
    depth_mm: int | None = None
    power_supplies: int | None = None
    psu_watts: int | None = None
    outlet_count: int | None = Field(default=None, ge=0, le=64)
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
    # Max electrical power the rack may draw (A+B), in watts.
    max_power_w: float | None = Field(default=None, ge=0)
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
    max_power_w: float | None = Field(default=None, ge=0)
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
    max_power_w: float | None = None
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
    # Which face of the rack the device is mounted on: 'front' (default,
    # occupies U slots — the occupancy endpoint counts only those) or
    # 'rear' (PDU-style: rendered on the rear elevation; with `side` set
    # it is drawn as a full-height vertical bar and needs no U position).
    face: str = Field(default="front", pattern="^(front|rear)$")
    # Rear 0U vertical PDUs: which side of the rear face ('left'|'right').
    side: str | None = Field(default=None, pattern="^(left|right)$")
    # PDU devices only: which rack power feed ('A'|'B') the PDU inlet is
    # plugged into — drives the color of its outlets and the per-feed
    # utilization gauge.
    feed: str | None = Field(default=None, pattern="^(A|B)$")
    # Rated max power of the device in watts (PDU: outlet rating; server:
    # PSU rating). Used by the rack power utilization view.
    max_power_w: float | None = Field(default=None, ge=0)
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
    face: str | None = Field(default=None, pattern="^(front|rear)$")
    side: str | None = Field(default=None, pattern="^(left|right)$")
    feed: str | None = Field(default=None, pattern="^(A|B)$")
    max_power_w: float | None = Field(default=None, ge=0)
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
    face: str = "front"
    side: str | None = None
    feed: str | None = None
    max_power_w: float | None = None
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


# -- power: panels, feeds, connections (NetBox-lite) --------------------------
# NetBox models PowerPanel -> PowerFeed (per rack, side A/B) -> cable -> PDU
# power port -> PDU power outlets -> cable -> device power ports. Here the
# cable objects are SHORTCUT to a direct edge: power_connections
# (pdu outlet_index -> device psu_index); the path device->PDU->feed->panel
# is a single join.


class PowerPanelCreate(BaseModel):
    site_id: int
    name: str = Field(min_length=1, max_length=128)


class PowerPanelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    site_id: int | None = None


class RoomPowerSourceCreate(BaseModel):
    room_id: int
    # 'A' | 'B' — at most two sources per room (unique room+side)
    side: str = Field(pattern="^(A|B)$")
    label: str | None = Field(default=None, max_length=128)
    # 'primary' | 'redundant' (NetBox PowerFeed.type)
    type: str = Field(default="primary", pattern="^(primary|redundant)$")
    # 'ac' | 'dc' (NetBox PowerFeed.supply)
    supply: str = Field(default="ac", pattern="^(ac|dc)$")
    # fed by a UPS
    ups: bool = False
    # rated max power of the source in watts; NULL = unknown
    max_power_w: float | None = Field(default=None, ge=0)


class RoomPowerSourceUpdate(BaseModel):
    label: str | None = Field(default=None, max_length=128)
    side: str | None = Field(default=None, pattern="^(A|B)$")
    type: str | None = Field(default=None, pattern="^(primary|redundant)$")
    supply: str | None = Field(default=None, pattern="^(ac|dc)$")
    ups: bool | None = None
    max_power_w: float | None = Field(default=None, ge=0)


class RoomPowerSourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_id: int
    side: str
    label: str | None = None
    type: str
    supply: str
    ups: bool
    max_power_w: float | None = None
    created_at: datetime


class PowerPanelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    site_id: int
    name: str
    created_at: datetime


class PowerFeedCreate(BaseModel):
    """One power feed from a panel to a rack, on side 'A' or 'B'
    (primary / redundant). At most one feed per (rack, side)."""

    panel_id: int
    rack_id: int
    side: str = Field(pattern="^(A|B)$")
    name: str | None = Field(default=None, max_length=128)
    voltage: int | None = Field(default=230, gt=0)
    amperage: float | None = Field(default=32.0, gt=0)
    phase: str = Field(default="single", pattern="^(single|three)$")
    # Max safe utilization of the feed, % of voltage*amperage (80% rule).
    max_utilization: int = Field(default=80, gt=0, le=100)


class PowerFeedUpdate(BaseModel):
    panel_id: int | None = None
    side: str | None = Field(default=None, pattern="^(A|B)$")
    name: str | None = Field(default=None, max_length=128)
    voltage: int | None = Field(default=None, gt=0)
    amperage: float | None = Field(default=None, gt=0)
    phase: str | None = Field(default=None, pattern="^(single|three)$")
    max_utilization: int | None = Field(default=None, gt=0, le=100)


class PowerFeedOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    panel_id: int
    rack_id: int
    side: str
    name: str | None = None
    voltage: int | None = None
    amperage: float | None = None
    phase: str = "single"
    max_utilization: int = 80
    panel_name: str | None = None
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _denorm_panel(cls, v):
        if isinstance(v, dict):
            return v
        panel = v.__dict__.get("panel")
        if panel is not None:
            d = dict(v.__dict__)
            d.setdefault("panel_name", panel.name)
            return d
        return v


class PowerConnectionCreate(BaseModel):
    """One power edge: outlet `outlet_index` of PDU `pdu_id` feeds PSU
    `psu_index` of `device_id` — all in the same rack. An outlet and a PSU
    accept at most ONE connection (uniqueness enforced 409)."""

    rack_id: int
    pdu_id: int
    outlet_index: int = Field(ge=1, le=64)
    device_id: int
    psu_index: int = Field(ge=1, le=8)


class PowerConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rack_id: int
    pdu_id: int
    outlet_index: int
    device_id: int
    psu_index: int
    feed: str | None = None  # denormalized from the PDU's feed (color)
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _denorm_feed(cls, v):
        if isinstance(v, dict):
            return v
        pdu = v.__dict__.get("pdu")
        if pdu is not None:
            d = dict(v.__dict__)
            d.setdefault("feed", pdu.feed)
            return d
        return v


class RackPowerPduOut(BaseModel):
    """A PDU racked in the rack, as seen by the rear view."""

    device_id: int
    hostname: str | None = None
    side: str | None = None
    feed: str | None = None
    outlet_count: int
    rack_position_start: int | None = None
    connected_outlets: list[int] = []
    max_power_w: float | None = None  # rated power of the PDU itself


class RackFeedUtilization(BaseModel):
    side: str
    feed_id: int | None = None
    label: str
    watts: float
    capacity_w: float
    pct: float
    # room power source of this side (None = not defined)
    source: "RoomPowerSourceOut | None" = None


class RackPowerOut(BaseModel):
    """Everything the graphical rear view needs in ONE request."""

    rack_id: int
    rack_max_power_w: float | None = None  # from the rack record
    sources: list[RoomPowerSourceOut] = []  # room-level A/B sources
    feeds: list[PowerFeedOut]
    pdus: list[RackPowerPduOut]
    connections: list[PowerConnectionOut]
    utilization: list[RackFeedUtilization]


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
