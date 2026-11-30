"""DCIM phase A tests: hierarchy, model catalog clone, placement rules,
mixed operator/tenant ownership — the coverage of the colocation offers.

SQLite in-process, ASGITransport (the standard project fixture pattern).
"""

from __future__ import annotations

import base64

import pytest
from httpx2 import ASGITransport, AsyncClient

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("INSECURE_DEV", "1")
    monkeypatch.setenv("ADMIN_2FA_REQUIRED", "0")

    from app.core import config
    config.get_settings.cache_clear()
    import app.core.db as db
    db._engine = None
    db._session_factory = None
    from app.bootstrap import ensure_schema
    await ensure_schema()

    from app.main import app
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def _admin_auth(client: AsyncClient) -> dict:
    resp = await client.post(
        "/auth/login", json={"username": "admin", "password": "admin"},
        headers={"X-Client-Label": "pytest"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _seed_hierarchy(client: AsyncClient, auth: dict) -> dict:
    """site → room → rack model → rack. Returns ids for placement tests."""
    resp = await client.post("/dcim/sites", json={"name": "DC Lyon"},
                             headers=auth)
    assert resp.status_code == 201, resp.text
    site_id = resp.json()["id"]

    resp = await client.post("/dcim/rooms", json={"site_id": site_id, "name": "Salle A", "width_m": 8.0, "length_m": 12.0, "height_m": 3.2},
                             headers=auth)
    assert resp.status_code == 201
    room_id = resp.json()["id"]

    resp = await client.post("/dcim/rack-models", json={
        "brand": "Rittal", "model_name": "XR 42U", "u_size": 42,
        "power_feeds": 2, "door_lock": True}, headers=auth)
    assert resp.status_code == 201
    rack_model_id = resp.json()["id"]

    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": rack_model_id,
        "name": "A03"}, headers=auth)
    assert resp.status_code == 201
    # The free-text `position` column is gone (revision 0010): the
    # payloads never carry it anymore — a stale client sending it is
    # silently ignored (pydantic default) and it is never echoed back.
    assert "position" not in resp.json()
    rack_id = resp.json()["id"]

    resp = await client.patch(f"/dcim/racks/{rack_id}",
                              json={"position": "row A"}, headers=auth)
    assert resp.status_code == 200
    assert "position" not in resp.json()

    resp = await client.post("/dcim/device-models", json={
        "category": "server", "brand": "Dell", "model_name": "PowerEdge R760",
        "height_u": 2, "power_supplies": 2, "psu_watts": 1400}, headers=auth)
    assert resp.status_code == 201
    server_model_id = resp.json()["id"]

    return {"site_id": site_id, "room_id": room_id, "rack_model_id": rack_model_id,
            "rack_id": rack_id, "server_model_id": server_model_id}


async def test_hierarchy_and_lists(client: AsyncClient):
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    resp = await client.get("/dcim/sites", headers=auth)
    assert resp.status_code == 200 and len(resp.json()) == 1
    resp = await client.get("/dcim/rooms", params={"site_id": ids["site_id"]},
                             headers=auth)
    assert len(resp.json()) == 1
    resp = await client.get("/dcim/racks", params={"room_id": ids["room_id"]},
                             headers=auth)
    assert resp.json()[0]["u_size"] == 42


async def test_list_endpoints_work_without_filter_params(client: AsyncClient):
    """The frontend cache loads the lookup lists WITHOUT any filter
    (dcim_content._load_cache): every optional filter must really be
    optional — `site_id: int | None` without a default is a REQUIRED
    query param in FastAPI and 422'd the whole /dcim page build."""
    auth = await _admin_auth(client)
    await _seed_hierarchy(client, auth)
    for path in ("/dcim/rooms", "/dcim/racks", "/dcim/devices",
                 "/dcim/device-models", "/dcim/rack-models"):
        resp = await client.get(path, headers=auth)
        assert resp.status_code == 200, f"{path} -> {resp.status_code} {resp.text}"
        assert isinstance(resp.json(), list)


async def test_model_clone_copies_characteristics(client: AsyncClient):
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    resp = await client.post(
        f"/dcim/device-models/{ids['server_model_id']}/clone",
        json={"model_name": "PowerEdge R760xd2"}, headers=auth)
    assert resp.status_code == 201, resp.text
    clone = resp.json()
    assert clone["model_name"] == "PowerEdge R760xd2"
    assert clone["brand"] == "Dell"
    assert clone["height_u"] == 2
    assert clone["psu_watts"] == 1400
    assert clone["id"] != ids["server_model_id"]


async def test_device_placement_rules(client: AsyncClient):
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    # Rack a 2U server at U1: occupies U1-U2.
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "hostname": "srv-01",
        "rack_id": ids["rack_id"], "rack_position_start": 1}, headers=auth)
    assert resp.status_code == 201, resp.text

    # Overlap: another 2U device at U2 must be rejected (409).
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "hostname": "srv-02",
        "rack_id": ids["rack_id"], "rack_position_start": 2}, headers=auth)
    assert resp.status_code == 409

    # No overlap at U3: ok.
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "hostname": "srv-02",
        "rack_id": ids["rack_id"], "rack_position_start": 3}, headers=auth)
    assert resp.status_code == 201

    # Out of bounds: 2U at U42 exceeds the 42U rack.
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "hostname": "srv-03",
        "rack_id": ids["rack_id"], "rack_position_start": 42}, headers=auth)
    assert resp.status_code == 422

    # Moving srv-01 up to U2 would overlap srv-02: rejected.
    resp = await client.patch("/dcim/devices/1", json={"rack_position_start": 2},
                              headers=auth)
    assert resp.status_code == 409

    # Occupancy reflects the two racked devices.
    resp = await client.get(f"/dcim/racks/{ids['rack_id']}/occupancy",
                               headers=auth)
    assert resp.status_code == 200
    occ = resp.json()
    assert occ["u_size"] == 42
    assert [(u["start"], u["end"]) for u in occ["occupied"]] == [(1, 2), (3, 4)]


async def test_rack_status_zrr(client: AsyncClient):
    """The 4th rack status 'zrr' is valid everywhere: create, patch,
    read back — and anything else is still rejected."""
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    resp = await client.post("/dcim/racks", json={
        "room_id": ids["room_id"], "rack_model_id": ids["rack_model_id"],
        "name": "Z-1", "status": "zrr"}, headers=auth)
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "zrr"
    rack_id = resp.json()["id"]

    resp = await client.patch(f"/dcim/racks/{rack_id}",
                              json={"status": "active"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["status"] == "active"

    resp = await client.patch(f"/dcim/racks/{rack_id}",
                              json={"status": "zrr"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["status"] == "zrr"

    # Unknown statuses are still rejected by the DTO pattern.
    resp = await client.patch(f"/dcim/racks/{rack_id}",
                              json={"status": "bogus"}, headers=auth)
    assert resp.status_code == 422

    # An empty zrr rack deletes fine.
    resp = await client.delete(f"/dcim/racks/{rack_id}", headers=auth)
    assert resp.status_code == 204


async def test_tenant_ownership_requires_tenant_id(client: AsyncClient):
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    # Colocation device without owner_tenant_id: rejected.
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "owner_type": "tenant"},
        headers=auth)
    assert resp.status_code == 422

    # With a tenant id (no FK yet — the tenants table arrives with phase D):
    # accepted, ownership recorded.
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "owner_type": "tenant",
        "owner_tenant_id": 7, "hostname": "client-fw"}, headers=auth)
    assert resp.status_code == 201
    body = resp.json()
    assert body["owner_type"] == "tenant" and body["owner_tenant_id"] == 7

    # Same rule for racks.
    resp = await client.post("/dcim/racks", json={
        "room_id": ids["room_id"], "rack_model_id": ids["rack_model_id"],
        "name": "CAGE-01", "owner_type": "tenant"}, headers=auth)
    assert resp.status_code == 422
    resp = await client.post("/dcim/racks", json={
        "room_id": ids["room_id"], "rack_model_id": ids["rack_model_id"],
        "name": "CAGE-01", "owner_type": "tenant", "owner_tenant_id": 7},
        headers=auth)
    assert resp.status_code == 201


async def test_reads_open_to_users_writes_require_admin(client: AsyncClient):
    auth = await _admin_auth(client)

    # A plain user (created by admin, must not change password here) can read.
    resp = await client.post("/users", json={"username": "viewer", "role": "user"},
                             headers=auth)
    assert resp.status_code == 201, resp.text
    password = resp.json().get("password") or resp.json().get("initial_password")
    resp = await client.post("/auth/login", json={"username": "viewer", "password": password},
                             headers={"X-Client-Label": "pytest"})
    assert resp.status_code == 200
    user_auth = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    resp = await client.get("/dcim/sites", headers=user_auth)
    assert resp.status_code == 200
    resp = await client.post("/dcim/sites", json={"name": "forbidden"},
                             headers=user_auth)
    assert resp.status_code == 403
    resp = await client.get("/dcim/sites")  # anonymous: rejected
    assert resp.status_code == 401


async def test_attachments_roundtrip(client: AsyncClient):
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    payload = base64.b64encode(b"PDF-QUOTE-CONTENTS").decode()
    resp = await client.post("/dcim/attachments", json={
        "entity_type": "rack", "entity_id": ids["rack_id"], "kind": "quote",
        "filename": "devis-baie-A03.pdf", "mime": "application/pdf",
        "data": payload}, headers=auth)
    assert resp.status_code == 201, resp.text

    # Listing carries metadata but no base64 payload.
    resp = await client.get("/dcim/attachments", params={
        "entity_type": "rack", "entity_id": ids["rack_id"]}, headers=auth)
    assert resp.status_code == 200 and resp.json()[0]["filename"] == "devis-baie-A03.pdf"
    assert "data" not in resp.json()[0]

    # Download returns the original bytes.
    resp = await client.get("/dcim/attachments/1/download", headers=auth)
    assert resp.status_code == 200 and resp.content == b"PDF-QUOTE-CONTENTS"

    # Invalid base64: rejected.
    resp = await client.post("/dcim/attachments", json={
        "entity_type": "rack", "entity_id": ids["rack_id"], "kind": "po",
        "filename": "x", "data": "!!!not-base64!!!"}, headers=auth)
    assert resp.status_code == 422


async def test_deletes_cascade_and_keep_devices(client: AsyncClient):
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    # A racked device.
    resp = await client.post("/dcim/devices", json={
        "device_model_id": ids["server_model_id"], "hostname": "srv-keep",
        "rack_id": ids["rack_id"], "rack_position_start": 1}, headers=auth)
    assert resp.status_code == 201
    device_id = resp.json()["id"]

    # Deleting a rack that still CONTAINS a device is FORBIDDEN (409).
    resp = await client.delete(f"/dcim/racks/{ids['rack_id']}", headers=auth)
    assert resp.status_code == 409
    assert "still contains" in resp.json()["detail"]
    # Deleting a room that still CONTAINS a rack is forbidden too (409).
    resp = await client.delete(f"/dcim/rooms/{ids['room_id']}", headers=auth)
    assert resp.status_code == 409
    # Un-rack the device first, then the rack deletes fine; the device
    # survives (stock).
    resp = await client.patch(f"/dcim/devices/{device_id}",
                              json={"rack_id": None}, headers=auth)
    assert resp.status_code == 200
    resp = await client.delete(f"/dcim/racks/{ids['rack_id']}", headers=auth)
    assert resp.status_code == 204
    # Empty room: now deletable.
    resp = await client.delete(f"/dcim/rooms/{ids['room_id']}", headers=auth)
    assert resp.status_code == 204
    resp = await client.get(f"/dcim/devices/{device_id}", headers=auth)
    assert resp.status_code == 200
    kept = resp.json()
    assert kept["rack_id"] is None

    # Deleting the site cascades rooms + racks; devices stay in stock.
    resp = await client.delete(f"/dcim/sites/{ids['site_id']}", headers=auth)
    assert resp.status_code == 204
    resp = await client.get("/dcim/sites", headers=auth)
    assert resp.json() == []
    resp = await client.get("/dcim/rooms", headers=auth)
    assert resp.json() == []
    resp = await client.get(f"/dcim/devices/{device_id}", headers=auth)
    assert resp.status_code == 200  # the machine survives its room

    # Models still in use cannot be deleted...
    resp = await client.delete(
        f"/dcim/device-models/{ids['server_model_id']}", headers=auth)
    assert resp.status_code == 409
    resp = await client.delete(
        f"/dcim/rack-models/{ids['rack_model_id']}", headers=auth)
    assert resp.status_code == 204  # ...but an unused rack model can

    # Devices can be deleted; models then become deletable.
    resp = await client.delete(f"/dcim/devices/{device_id}", headers=auth)
    assert resp.status_code == 204
    resp = await client.delete(
        f"/dcim/device-models/{ids['server_model_id']}", headers=auth)
    assert resp.status_code == 204
    resp = await client.get(f"/dcim/devices/{device_id}", headers=auth)
    assert resp.status_code == 404


async def test_model_update_endpoints(client: AsyncClient):
    """PUT on both catalogs: partial edit, audit + 404 on unknown model."""
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    resp = await client.put(
        f"/dcim/rack-models/{ids['rack_model_id']}",
        json={"model_name": "XR 48U", "u_size": 48}, headers=auth)
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert updated["model_name"] == "XR 48U" and updated["u_size"] == 48
    assert updated["brand"] == "Rittal"  # untouched fields survive

    resp = await client.put(
        f"/dcim/device-models/{ids['server_model_id']}",
        json={"psu_watts": 1600}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["psu_watts"] == 1600
    assert resp.json()["height_u"] == 2

    resp = await client.put("/dcim/rack-models/99999",
                            json={"brand": "X"}, headers=auth)
    assert resp.status_code == 404
    resp = await client.put("/dcim/device-models/99999",
                            json={"brand": "X"}, headers=auth)
    assert resp.status_code == 404

    # Non-admin writes stay rejected on the new endpoints too.
    resp = await client.put(f"/dcim/rack-models/{ids['rack_model_id']}",
                            json={"u_size": 42})
    assert resp.status_code in (401, 403)


async def test_model_photos_and_drag_move(client: AsyncClient):
    """Front/rear photo attachments (image_* kinds) and the drag & drop move
    path: PATCH rack_position_start with backend fit/overlap re-validation."""
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)
    rack_id, mid = ids["rack_id"], ids["server_model_id"]

    png = base64.b64encode(b"\x89PNG-fake-bytes").decode()
    resp = await client.post("/dcim/attachments", json={
        "entity_type": "device_model", "entity_id": mid,
        "kind": "image_front", "filename": "r760-front.png",
        "mime": "image/png", "data": png}, headers=auth)
    assert resp.status_code == 201, resp.text
    aid = resp.json()["id"]
    # any other kind stays rejected (pydantic pattern)
    resp = await client.post("/dcim/attachments", json={
        "entity_type": "device_model", "entity_id": mid,
        "kind": "photo", "filename": "x.png", "data": png}, headers=auth)
    assert resp.status_code == 422
    # the photo downloads with its mime type (inline <img> display)
    resp = await client.get(f"/dcim/attachments/{aid}/download", headers=auth)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/png")

    resp = await client.post("/dcim/devices", json={
        "device_model_id": mid, "hostname": "srv1",
        "rack_id": rack_id, "rack_position_start": 10}, headers=auth)
    assert resp.status_code == 201
    d1 = resp.json()["id"]
    resp = await client.post("/dcim/devices", json={
        "device_model_id": mid, "hostname": "srv2",
        "rack_id": rack_id, "rack_position_start": 20}, headers=auth)
    assert resp.status_code == 201

    # drag & drop to a free slot → move (U16-17, height 2U)
    resp = await client.patch(f"/dcim/devices/{d1}",
                              json={"rack_position_start": 16}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["rack_position_start"] == 16
    # drop overlapping another device → 409
    resp = await client.patch(f"/dcim/devices/{d1}",
                              json={"rack_position_start": 20}, headers=auth)
    assert resp.status_code == 409
    # drop out of bounds → 422
    resp = await client.patch(f"/dcim/devices/{d1}",
                              json={"rack_position_start": 42}, headers=auth)
    assert resp.status_code == 422


async def test_site_is_a_pure_group(client: AsyncClient):
    """A site is a logical grouping (v8.24): no address, no GPS — the
    address/lat/lng fields are REJECTED, rooms carry the physical data."""
    auth = await _admin_auth(client)
    resp = await client.post("/dcim/sites", json={
        "name": "DC Grenoble",
        "latitude": 45.1885, "longitude": 5.7245}, headers=auth)
    assert resp.status_code == 422  # extra fields refused (pydantic)
    resp = await client.post("/dcim/sites", json={
        "name": "DC Grenoble", "address": "1 rue X"}, headers=auth)
    assert resp.status_code == 422

    resp = await client.post("/dcim/sites", json={"name": "DC Grenoble"},
                             headers=auth)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"id", "name", "created_at"}

    # PUT: name only
    resp = await client.put(f'/dcim/sites/{body["id"]}',
                            json={"name": "DC Grenoble Est"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["name"] == "DC Grenoble Est"
    resp = await client.put(f'/dcim/sites/{body["id"]}',
                            json={"latitude": 1.0}, headers=auth)
    assert resp.status_code == 422


async def test_geocode_address_ban_first_for_french(client: AsyncClient,
                                                      monkeypatch):
    """French-looking addresses (5-digit postcode / 'france') are geocoded
    via the BAN first — house-number precise — and only fall back to
    Nominatim when the BAN has no answer. Non-French queries never touch
    the BAN."""
    from app.core import geocode as geo
    calls: list = []

    def fake_geocode(query: str):
        calls.append(query)
        return (48.1, 2.3)

    def fake_ban(query: str, limit: int = 5):
        calls.append(("BAN", query))
        return (45.766997, 4.887195) if "rue de France" in query else None

    monkeypatch.setattr(geo, "geocode", fake_geocode)
    monkeypatch.setattr(geo, "ban_search", fake_ban)
    geo._CACHE.clear()

    # French address: BAN answers -> Nominatim never called
    assert geo.geocode_address("12 rue de France, 69100 Villeurbanne") == \
        (45.766997, 4.887195)
    assert ("BAN", "12 rue de France, 69100 Villeurbanne") in calls
    assert not any(isinstance(c, str) for c in calls)

    # French address unknown to the BAN -> Nominatim fallback
    calls.clear()
    assert geo.geocode_address("1 rue X, 38000 Grenoble") == (48.1, 2.3)
    assert any(isinstance(c, str) and "38000" in c for c in calls)

    # non-French query -> BAN never called
    calls.clear()
    assert geo.geocode_address("Alexanderplatz, Berlin") == (48.1, 2.3)
    assert not any(isinstance(c, tuple) for c in calls)


async def test_room_geocoded_from_address(client: AsyncClient, monkeypatch):
    """Rooms get geocoded from their address (v8.24: the address moved
    from sites to rooms). Editing the address of a pinned room MOVES it
    to the geocoded point — unless the same payload carries explicit
    coordinates (a map move), which always win."""
    from app.core import geocode as geo
    calls: list = []

    def fake_geocode(query: str):
        calls.append(query)
        return (45.1885, 5.7245) if "Grenoble" in query else None

    monkeypatch.setattr(geo, "geocode", fake_geocode)
    # BAN is French-first: keep it off the network in tests (the fake
    # below covers the BAN-priority test separately)
    monkeypatch.setattr(geo, "ban_search", lambda q, limit=5: None)
    auth = await _admin_auth(client)
    resp = await client.post("/dcim/sites", json={"name": "DC Grenoble"},
                             headers=auth)
    site_id = resp.json()["id"]

    # created with an address, no coordinates → geocoded and stored
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Salle 1",
        "address": "1 rue X, 38000 Grenoble", "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    assert resp.status_code == 201
    body = resp.json()
    assert body["latitude"] == 45.1885 and body["longitude"] == 5.7245
    assert body["address"] == "1 rue X, 38000 Grenoble"

    # explicit coordinates win, no geocoding attempt
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Salle 2",
        "address": "2 rue Y, 38000 Grenoble",
        "latitude": 10.0, "longitude": 20.0, "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    assert resp.json()["latitude"] == 10.0 and resp.json()["longitude"] == 20.0
    assert "2 rue Y" not in str(calls)

    # no address → no coordinates, no attempt
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Salle 3", "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    assert resp.json()["latitude"] is None

    # editing the address of a coordinate-less room backfills them
    rid = resp.json()["id"]
    resp = await client.put(f"/dcim/rooms/{rid}", json={
        "address": "3 rue Z, 38000 Grenoble"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["latitude"] == 45.1885

    # v8.x: editing the ADDRESS of a PINNED room MOVES it to the geocoded
    # point (the address wins over the previous pin)
    calls.clear()
    resp = await client.put(f"/dcim/rooms/{rid}", json={
        "address": "4 rue W, 38000 Grenoble"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["latitude"] == 45.1885
    assert resp.json()["longitude"] == 5.7245
    assert any("4 rue W" in c for c in calls)

    # an UNCHANGED address never re-geocodes (the panel sends the address
    # on every save — only a real change may move the room)
    calls.clear()
    resp = await client.put(f"/dcim/rooms/{rid}", json={
        "name": "Salle 3 renamed",
        "address": "4 rue W, 38000 Grenoble"}, headers=auth)
    assert resp.status_code == 200
    assert calls == []
    assert resp.json()["latitude"] == 45.1885

    # coordinates in the SAME payload always win: a map move sends
    # lat/lon + the reverse-geocoded address together, the pin drop is
    # the authoritative position (no re-geocode, no drift)
    calls.clear()
    resp = await client.put(f"/dcim/rooms/{rid}", json={
        "address": "5 rue V, 38000 Grenoble",
        "latitude": 1.0, "longitude": 2.0}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["latitude"] == 1.0 and resp.json()["longitude"] == 2.0
    assert calls == []


async def test_room_coordinates(client: AsyncClient):
    """Rooms carry their own optional GPS (v8.24: NOT inherited from the
    site anymore); updated via PUT /rooms/{id}."""
    auth = await _admin_auth(client)
    ids = await _seed_hierarchy(client, auth)

    # created without coordinates → no coordinates (a room without GPS
    # is simply not on the map)
    resp = await client.post("/dcim/rooms", json={
        "site_id": ids["site_id"], "name": "Salle GPS", "width_m": 8.0, "length_m": 12.0, "height_m": 3.2},
        headers=auth)
    assert resp.status_code == 201, resp.text
    room_id = resp.json()["id"]
    assert resp.json()["latitude"] is None

    # explicit coordinates round-trip
    resp = await client.put(f"/dcim/rooms/{room_id}",
                            json={"latitude": 11.0, "longitude": 21.0},
                            headers=auth)
    assert resp.status_code == 200
    assert resp.json()["latitude"] == 11.0 and resp.json()["longitude"] == 21.0

    # PUT moves the room (Ctrl+click "drop" on the map)
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "latitude": 12.0, "longitude": 22.0}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["latitude"] == 12.0


async def test_room_dimensions_required_at_creation(client: AsyncClient):
    """Room dimensions (width_m/length_m/height_m) are REQUIRED on POST
    /dcim/rooms: a room without them cannot host positioned racks (the
    2D plan is drawn from them). PUT keeps them optional so legacy rows
    stay editable — and a rack placement into a dimless room still 422s
    (guard kept, see test_rack_room_plan_placement)."""
    auth = await _admin_auth(client)
    resp = await client.post("/dcim/sites", json={"name": "DC Dims"},
                             headers=auth)
    assert resp.status_code == 201, resp.text
    site_id = resp.json()["id"]

    # missing all three -> 422
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "NoDims"}, headers=auth)
    assert resp.status_code == 422
    # missing only the height -> 422
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "NoHeight",
        "width_m": 8.0, "length_m": 12.0}, headers=auth)
    assert resp.status_code == 422
    # non-positive -> 422 (gt=0)
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Zero",
        "width_m": 0.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    assert resp.status_code == 422
    # full dimensions -> 201 and they round-trip
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "WithDims",
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert (body["width_m"], body["length_m"], body["height_m"]) == (
        8.0, 12.0, 3.2)

    # PUT must never CLEAR a dimension (explicit null -> 422, the
    # "salle verte" bug: a save with an empty height wiped it to NULL)
    resp = await client.put(f"/dcim/rooms/{body['id']}", json={
        "width_m": None}, headers=auth)
    assert resp.status_code == 422
    # a full new set still works
    resp = await client.put(f"/dcim/rooms/{body['id']}", json={
        "width_m": 9.0, "length_m": 13.0, "height_m": 3.0}, headers=auth)
    assert resp.status_code == 200
    assert (resp.json()["width_m"], resp.json()["length_m"],
            resp.json()["height_m"]) == (9.0, 13.0, 3.0)


async def test_rack_room_plan_placement(client: AsyncClient):
    """2D room plan (option B): bounds, overlap, rotation and pairing
    rules — same conventions as the U-map (422 overflow, 409 overlap)."""
    auth = await _admin_auth(client)
    resp = await client.post("/dcim/sites", json={"name": "DC Plan"}, headers=auth)
    assert resp.status_code == 201
    site_id = resp.json()["id"]
    resp = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Salle P", "width_m": 10.0,
        "length_m": 8.0, "height_m": 4.0}, headers=auth)
    assert resp.status_code == 201, resp.text
    room_id = resp.json()["id"]
    resp = await client.post("/dcim/rack-models", json={
        "brand": "Rittal", "model_name": "42U", "u_size": 42,
        "width_mm": 600, "depth_mm": 1000}, headers=auth)
    assert resp.status_code == 201, resp.text
    model_id = resp.json()["id"]

    # Placed in bounds: ok.
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A01",
        "x_m": 0.0, "y_m": 0.0}, headers=auth)
    assert resp.status_code == 201, resp.text
    assert resp.json()["x_m"] == 0.0 and resp.json()["rotation"] is None

    # Touching rack (a row): allowed at x = 0.6 (no overlap, shared edge).
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A02",
        "x_m": 0.6, "y_m": 0.0}, headers=auth)
    assert resp.status_code == 201, resp.text
    a02 = resp.json()["id"]

    # Overlap: A03 straddles A01 and A02 -> 409.
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A03",
        "x_m": 0.3, "y_m": 0.0}, headers=auth)
    assert resp.status_code == 409

    # Out of bounds (x 9.6 + width 0.6 > 10): 422.
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A04",
        "x_m": 9.6, "y_m": 0.0}, headers=auth)
    assert resp.status_code == 422

    # Rotation swaps the footprint (1.0 m along x at 90°): 9.5 + 1.0 > 10.
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A05",
        "x_m": 9.5, "y_m": 0.0, "rotation": 90}, headers=auth)
    assert resp.status_code == 422
    # ...but fits at x = 9.0 (touching the wall).
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A05",
        "x_m": 9.0, "y_m": 5.0, "rotation": 90}, headers=auth)
    assert resp.status_code == 201, resp.text

    # Coordinates must be paired; rotation must be a quarter turn.
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A06",
        "x_m": 2.0}, headers=auth)
    assert resp.status_code == 422
    resp = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id, "name": "A06",
        "x_m": 2.0, "y_m": 2.0, "rotation": 45}, headers=auth)
    assert resp.status_code == 422

    # A room without dimensions cannot host a placed rack. Creation now
    # REQUIRES the dimensions (422 without them, see
    # test_room_dimensions_required_at_creation), so a dimless LEGACY row
    # is inserted directly via the ORM.
    from app.core import db as _db
    from app.core.db import RoomRecord
    async with _db.get_session_factory()() as s:
        legacy = RoomRecord(site_id=site_id, name="Salle Q")
        s.add(legacy)
        await s.flush()
        plain_room = legacy.id
        await s.commit()
    # partial or null dimension updates on it are rejected (all-or-nothing)
    resp = await client.put(f"/dcim/rooms/{plain_room}", json={
        "width_m": 8.0}, headers=auth)
    assert resp.status_code == 422
    resp = await client.put(f"/dcim/rooms/{plain_room}", json={
        "height_m": None}, headers=auth)
    assert resp.status_code == 422
    resp = await client.post("/dcim/racks", json={
        "room_id": plain_room, "rack_model_id": model_id, "name": "B01",
        "x_m": 1.0, "y_m": 1.0}, headers=auth)
    assert resp.status_code == 422

    # Moving A02 onto A01: overlap -> 409; moving it in the room: 200.
    resp = await client.patch(f"/dcim/racks/{a02}", json={
        "x_m": 0.1, "y_m": 0.0}, headers=auth)
    assert resp.status_code == 409
    resp = await client.patch(f"/dcim/racks/{a02}", json={
        "x_m": 5.0, "y_m": 5.0, "rotation": 180}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["rotation"] == 180


@pytest.mark.asyncio
async def test_room_resize_keeps_racks_inside(client: AsyncClient):
    """A room resized below its placed racks must be REFUSED (422) with
    a message naming the minimum size — whatever the edit path (the
    plan's draggable edges clamp client-side, the dimensions dialog
    pre-checks, but the backend is the authority: the dialog path once
    left racks visually outside the room)."""
    auth = await _admin_auth(client)
    site = await client.post("/dcim/sites", json={"name": "Z Resize"},
                             headers=auth)
    site_id = site.json()["id"]
    room = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Z Room",
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    room_id = room.json()["id"]
    model = await client.post("/dcim/rack-models", json={
        "brand": "APC", "model_name": "ZR", "u_size": 42,
        "width_mm": 600, "depth_mm": 1000}, headers=auth)
    model_id = model.json()["id"]
    rack = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id,
        "name": "Z Rack", "x_m": 7.0, "y_m": 10.0}, headers=auth)
    assert rack.status_code == 201, rack.text

    # 6m wide is below the rack's far edge (7.0 + 0.6 = 7.6): refused.
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 6.0, "length_m": 12.0}, headers=auth)
    assert resp.status_code == 422
    assert "Z Rack" in resp.json()["detail"]

    # 5m long is below the rack's bottom edge (10.0 + 1.0 = 11.0).
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 8.0, "length_m": 5.0}, headers=auth)
    assert resp.status_code == 422

    # A size that still contains the rack passes; after moving the rack
    # the smaller resize is allowed.
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 7.6, "length_m": 11.0}, headers=auth)
    assert resp.status_code == 200, resp.text
    rack_id = rack.json()["id"]
    await client.patch(f"/dcim/racks/{rack_id}", json={
        "x_m": 1.0, "y_m": 1.0}, headers=auth)
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 3.0, "length_m": 3.0}, headers=auth)
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_room_origin_move_shifts_racks_atomically(client: AsyncClient):
    """The plan's LEFT/TOP edges move the room's ORIGIN: the sent PUT
    carries shift_placed_racks and the server shifts every placed rack
    BY THE ROOM'S DELTA in the same transaction, then validates the
    SHIFTED geometry. The pre-shift validation (bug) rejected perfectly
    legal moves: a rack on the far right overflowed the smaller width
    BEFORE its own shift could relocate it."""
    auth = await _admin_auth(client)
    site = await client.post("/dcim/sites", json={"name": "Z Origin"},
                             headers=auth)
    room = await client.post("/dcim/rooms", json={
        "site_id": site.json()["id"], "name": "Z Origin Room",
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)
    room_id = room.json()["id"]
    model = await client.post("/dcim/rack-models", json={
        "brand": "APC", "model_name": "ZO", "u_size": 42}, headers=auth)
    model_id = model.json()["id"]
    rack = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": model_id,
        "name": "Z Far Rack", "x_m": 7.0, "y_m": 10.8}, headers=auth)
    assert rack.status_code == 201, rack.text
    rack_id = rack.json()["id"]

    # Left edge dragged to 6 m (shift = -2): the rack would overflow
    # the 6 m width BEFORE its shift (7.0 + 0.6 > 6) — with the atomic
    # directive the move is legal: the rack lands at 5.0 + 0.6 <= 6.
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 6.0, "shift_placed_racks": True}, headers=auth)
    assert resp.status_code == 200, resp.text
    moved = await client.get(f"/dcim/racks/{rack_id}", headers=auth)
    assert moved.json()["x_m"] == 5.0
    assert moved.json()["y_m"] == 10.8

    # With the directive the relative geometry is PRESERVED: a shrink
    # stays legal as long as the rack keeps fitting relative to the
    # origin — the true limit of an origin move is the rack going
    # NEGATIVE (past the room's origin): with the rack at x=5.0 in a
    # 6 m room, a 0.5 m width would push it to -0.5.
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 0.5, "shift_placed_racks": True}, headers=auth)
    assert resp.status_code == 422
    got = await client.get("/dcim/rooms", params={"site_id":
                                site.json()["id"]}, headers=auth)
    after = next(r for r in got.json() if r["id"] == room_id)
    assert after["width_m"] == 6.0  # refused, nothing applied

    # Without the directive, a plain shrink below the racks is still
    # refused (racks never move on a plain resize).
    resp = await client.put(f"/dcim/rooms/{room_id}", json={
        "width_m": 5.3}, headers=auth)
    assert resp.status_code == 422
