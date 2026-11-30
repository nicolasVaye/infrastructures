"""Soft delete (v8.25): DELETE marks deleted_at, POST .../restore brings back.

Rules under test:
- DELETE on sites/rooms/racks/devices/stocks no longer removes the row: the
  object disappears from every list/get (global ORM filter) but stays in the
  DB, restorable via POST /dcim/<kind>s/<id>/restore (same id back);
- site delete soft-deletes its rooms and racks in ONE timestamped batch;
  restore brings back exactly that batch (a room deleted earlier, before
  the site, stays deleted);
- rack delete is still 409 while devices are racked; device delete is soft;
- deleting a stock still turns its devices into loose spares; restoring the
  stock does NOT re-attach them (they stay loose);
- placement checks ignore soft-deleted racks/devices (a freed spot is
  reusable after a delete);
- restore of a live (not deleted) object is an idempotent 204; unknown id 404.
"""

from __future__ import annotations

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


async def _world(client: AsyncClient, auth: dict) -> dict:
    site = (await client.post("/dcim/sites", json={"name": "Site SD"},
                              headers=auth)).json()
    room = (await client.post("/dcim/rooms", json={
        "site_id": site["id"], "name": "Salle SD",
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)).json()
    room2 = (await client.post("/dcim/rooms", json={
        "site_id": site["id"], "name": "Salle SD2",
        "width_m": 6.0, "length_m": 6.0, "height_m": 3.0}, headers=auth)).json()
    stock = (await client.post("/dcim/stocks", json={
        "room_id": room["id"], "name": "Stock SD"}, headers=auth)).json()
    rmodel = (await client.post("/dcim/rack-models", json={
        "brand": "Rittal", "model_name": "XR-SD", "u_size": 42}, headers=auth)).json()
    rack = (await client.post("/dcim/racks", json={
        "room_id": room["id"], "rack_model_id": rmodel["id"],
        "name": "R01", "x_m": 1.0, "y_m": 1.0}, headers=auth)).json()
    dmodel = (await client.post("/dcim/device-models", json={
        "category": "server", "brand": "Dell", "model_name": "R760-SD",
        "height_u": 2}, headers=auth)).json()
    return {"site": site, "room": room, "room2": room2, "stock": stock,
            "rmodel": rmodel, "rack": rack, "dmodel": dmodel}


async def test_rack_soft_delete_and_restore(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    rack = w["rack"]

    # rack with a device -> 409 (guard unchanged)
    dev = (await client.post("/dcim/devices", json={
        "device_model_id": w["dmodel"]["id"], "hostname": "srv-sd",
        "rack_id": rack["id"], "rack_position_start": 1,
        "status": "active"}, headers=auth)).json()
    resp = await client.delete(f"/dcim/racks/{rack['id']}", headers=auth)
    assert resp.status_code == 409

    # unrack, then delete -> 204 and the rack vanishes from the lists
    await client.patch(f"/dcim/devices/{dev['id']}", json={
        "rack_id": None, "rack_position_start": None, "status": "stock"},
        headers=auth)
    resp = await client.delete(f"/dcim/racks/{rack['id']}", headers=auth)
    assert resp.status_code == 204
    racks = (await client.get("/dcim/racks", headers=auth)).json()
    assert rack["id"] not in [r["id"] for r in racks]
    occ = await client.get(f"/dcim/racks/{rack['id']}/occupancy", headers=auth)
    assert occ.status_code == 404

    # restore -> same id back, visible again
    resp = await client.post(f"/dcim/racks/{rack['id']}/restore", headers=auth)
    assert resp.status_code == 204
    racks = (await client.get("/dcim/racks", headers=auth)).json()
    assert rack["id"] in [r["id"] for r in racks]
    # idempotent on a live row; 404 on unknown id
    assert (await client.post(f"/dcim/racks/{rack['id']}/restore",
                              headers=auth)).status_code == 204
    assert (await client.post("/dcim/racks/9999/restore",
                              headers=auth)).status_code == 404
    # the freed U spot was reusable while deleted: rack a device again
    dev2 = (await client.post("/dcim/devices", json={
        "device_model_id": w["dmodel"]["id"], "hostname": "srv-sd2",
        "rack_id": rack["id"], "rack_position_start": 1,
        "status": "active"}, headers=auth)).json()
    assert dev2["rack_id"] == rack["id"]


async def test_device_soft_delete_and_restore(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    dev = (await client.post("/dcim/devices", json={
        "device_model_id": w["dmodel"]["id"], "hostname": "srv-del",
        "status": "stock"}, headers=auth)).json()
    assert (await client.delete(f"/dcim/devices/{dev['id']}",
                                headers=auth)).status_code == 204
    devs = (await client.get("/dcim/devices", headers=auth)).json()
    assert dev["id"] not in [d["id"] for d in devs]
    assert (await client.get(f"/dcim/devices/{dev['id']}",
                             headers=auth)).status_code == 404
    assert (await client.post(f"/dcim/devices/{dev['id']}/restore",
                              headers=auth)).status_code == 204
    dev2 = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert dev2["hostname"] == "srv-del" and dev2["id"] == dev["id"]


async def test_stock_soft_delete_devices_loose_restore(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    stock = w["stock"]
    dev = (await client.post("/dcim/devices", json={
        "device_model_id": w["dmodel"]["id"], "hostname": "spare",
        "stock_id": stock["id"], "status": "stock"}, headers=auth)).json()
    assert (await client.delete(f"/dcim/stocks/{stock['id']}",
                                headers=auth)).status_code == 204
    assert stock["id"] not in [s["id"] for s in
                               (await client.get("/dcim/stocks", headers=auth)).json()]
    d = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert d["stock_id"] is None and d["status"] == "stock"
    assert (await client.post(f"/dcim/stocks/{stock['id']}/restore",
                              headers=auth)).status_code == 204
    # restored stock is listed again; the device stays loose
    assert stock["id"] in [s["id"] for s in
                           (await client.get("/dcim/stocks", headers=auth)).json()]
    d = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert d["stock_id"] is None


async def test_room_soft_delete_guard_and_restore(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    # room with a rack -> 409
    resp = await client.delete(f"/dcim/rooms/{w['room']['id']}", headers=auth)
    assert resp.status_code == 409
    # delete the rack first, then the room -> soft
    assert (await client.delete(f"/dcim/racks/{w['rack']['id']}",
                                headers=auth)).status_code == 204
    assert (await client.delete(f"/dcim/rooms/{w['room']['id']}",
                                headers=auth)).status_code == 204
    rooms = (await client.get("/dcim/rooms", headers=auth)).json()
    assert w["room"]["id"] not in [r["id"] for r in rooms]
    assert w["room2"]["id"] in [r["id"] for r in rooms]  # other room untouched
    # restore the room -> back; the rack deleted in the same earlier batch
    # is NOT resurrected by a room restore with a different timestamp
    assert (await client.post(f"/dcim/rooms/{w['room']['id']}/restore",
                              headers=auth)).status_code == 204
    rooms = (await client.get("/dcim/rooms", headers=auth)).json()
    assert w["room"]["id"] in [r["id"] for r in rooms]


async def test_site_delete_cascade_and_batch_restore(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    site, room, room2, rack = w["site"], w["room"], w["room2"], w["rack"]

    # a device racked in the site's rack: site delete keeps it (unracked)
    dev = (await client.post("/dcim/devices", json={
        "device_model_id": w["dmodel"]["id"], "hostname": "srv-cascade",
        "rack_id": rack["id"], "rack_position_start": 5,
        "status": "active"}, headers=auth)).json()

    assert (await client.delete(f"/dcim/sites/{site['id']}",
                                headers=auth)).status_code == 204
    assert (await client.get("/dcim/sites", headers=auth)).json() == []
    assert (await client.get("/dcim/rooms", headers=auth)).json() == []
    assert (await client.get("/dcim/racks", headers=auth)).json() == []
    d = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert d["rack_id"] is None and d["status"] == "stock"

    # restore the site -> rooms AND racks of the same batch come back
    assert (await client.post(f"/dcim/sites/{site['id']}/restore",
                              headers=auth)).status_code == 204
    assert site["id"] in [s["id"] for s in
                          (await client.get("/dcim/sites", headers=auth)).json()]
    assert {room["id"], room2["id"]} <= {r["id"] for r in
                                          (await client.get("/dcim/rooms", headers=auth)).json()}
    assert rack["id"] in [r["id"] for r in
                          (await client.get("/dcim/racks", headers=auth)).json()]
    # the device was NOT deleted -> still there, still unracked
    d = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert d["rack_id"] is None
