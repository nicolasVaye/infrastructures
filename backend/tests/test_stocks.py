"""Named stocks attached to a room (DCIM): CRUD + the same-site rule.

Rules under test:
- a stock is named and attached to a room; names are unique PER ROOM;
- a device can live in a stock (stock_id set, status forced 'stock');
- a room may only rack devices coming from stocks of the SAME SITE —
  racking a device whose stock belongs to another site is a 422;
- racking clears stock_id; unracking can target a stock of the same site;
- deleting a stock turns its devices into loose spares (stock_id NULL);
- deleting a rack also clears stock_id on its devices.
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
    """Two sites, each with a room (dims), a stock, a rack model, a rack,
    a device model."""
    out = {}
    for tag in ("A", "B"):
        site = (await client.post("/dcim/sites", json={"name": f"Site {tag}"},
                                  headers=auth)).json()
        room = (await client.post("/dcim/rooms", json={
            "site_id": site["id"], "name": f"Salle {tag}",
            "width_m": 8.0, "length_m": 12.0, "height_m": 3.2}, headers=auth)).json()
        stock = (await client.post("/dcim/stocks", json={
            "room_id": room["id"], "name": f"Stock {tag}"}, headers=auth)).json()
        rmodel = (await client.post("/dcim/rack-models", json={
            "brand": "Rittal", "model_name": f"XR {tag}", "u_size": 42,
            "width_mm": 600, "depth_mm": 1200}, headers=auth)).json()
        rack = (await client.post("/dcim/racks", json={
            "room_id": room["id"], "rack_model_id": rmodel["id"],
            "name": f"R{tag}01"}, headers=auth)).json()
        dmodel = (await client.post("/dcim/device-models", json={
            "category": "server", "brand": "Dell",
            "model_name": f"R760-{tag}", "height_u": 2}, headers=auth)).json()
        out[tag] = {"site": site, "room": room, "stock": stock,
                    "rack": rack, "dmodel": dmodel}
    return out


async def test_stock_crud(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    room_a, room_b = w["A"]["room"], w["B"]["room"]

    # duplicate name in the SAME room -> 409
    resp = await client.post("/dcim/stocks", json={
        "room_id": room_a["id"], "name": "Stock A"}, headers=auth)
    assert resp.status_code == 409
    # same name in ANOTHER room -> 201
    resp = await client.post("/dcim/stocks", json={
        "room_id": room_b["id"], "name": "Stock A"}, headers=auth)
    assert resp.status_code == 201, resp.text
    # unknown room -> 404
    resp = await client.post("/dcim/stocks", json={
        "room_id": 9999, "name": "X"}, headers=auth)
    assert resp.status_code == 404

    # list + room filter + device_count
    all_stocks = (await client.get("/dcim/stocks", headers=auth)).json()
    assert len(all_stocks) == 3
    only_a = (await client.get(f"/dcim/stocks?room_id={room_a['id']}",
                               headers=auth)).json()
    assert [s["name"] for s in only_a] == ["Stock A"]

    # rename -> 200; rename to an existing name -> 409
    sid = only_a[0]["id"]
    resp = await client.patch(f"/dcim/stocks/{sid}", json={"name": "Réserve"},
                              headers=auth)
    assert resp.status_code == 200 and resp.json()["name"] == "Réserve"
    resp = await client.post("/dcim/stocks", json={
        "room_id": room_a["id"], "name": "Other"}, headers=auth)
    assert resp.status_code == 201
    other_id = resp.json()["id"]
    resp = await client.patch(f"/dcim/stocks/{sid}", json={"name": "Other"},
                              headers=auth)
    assert resp.status_code == 409

    # delete -> 204; unknown -> 404
    resp = await client.delete(f"/dcim/stocks/{other_id}", headers=auth)
    assert resp.status_code == 204
    resp = await client.delete(f"/dcim/stocks/{other_id}", headers=auth)
    assert resp.status_code == 404


async def test_device_in_stock_and_same_site_rule(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    a, b = w["A"], w["B"]

    # device created directly in stock A -> stock_id set, status 'stock'
    resp = await client.post("/dcim/devices", json={
        "device_model_id": a["dmodel"]["id"], "hostname": "spare-a",
        "stock_id": a["stock"]["id"]}, headers=auth)
    assert resp.status_code == 201, resp.text
    dev = resp.json()
    assert dev["stock_id"] == a["stock"]["id"] and dev["status"] == "stock"

    # device_count on the stock reflects it
    stocks = (await client.get(f"/dcim/stocks?room_id={a['room']['id']}",
                               headers=auth)).json()
    assert stocks[0]["device_count"] == 1

    # racking it in a rack of the SAME site -> 200, stock_id cleared
    resp = await client.patch(f"/dcim/devices/{dev['id']}", json={
        "rack_id": a["rack"]["id"], "rack_position_start": 1,
        "status": "active"}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["rack_id"] == a["rack"]["id"]
    assert resp.json()["stock_id"] is None

    # a device in stock B (site B) can NOT be racked in site A -> 422
    resp = await client.post("/dcim/devices", json={
        "device_model_id": b["dmodel"]["id"], "hostname": "spare-b",
        "stock_id": b["stock"]["id"]}, headers=auth)
    dev_b = resp.json()
    resp = await client.patch(f"/dcim/devices/{dev_b['id']}", json={
        "rack_id": a["rack"]["id"], "rack_position_start": 10}, headers=auth)
    assert resp.status_code == 422
    assert "another site" in resp.text

    # same-site racking works
    resp = await client.patch(f"/dcim/devices/{dev_b['id']}", json={
        "rack_id": b["rack"]["id"], "rack_position_start": 1}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["stock_id"] is None

    # unrack into a stock of ANOTHER site (while still racked in B) -> 422
    resp = await client.patch(f"/dcim/devices/{dev_b['id']}", json={
        "rack_id": None, "rack_position_start": None,
        "stock_id": a["stock"]["id"]}, headers=auth)
    assert resp.status_code == 422
    assert "another site" in resp.text
    # unrack into a stock of the SAME site -> ok
    resp = await client.patch(f"/dcim/devices/{dev_b['id']}", json={
        "rack_id": None, "rack_position_start": None,
        "stock_id": b["stock"]["id"]}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["stock_id"] == b["stock"]["id"]
    assert resp.json()["status"] == "stock"
    # explicit stock_id=None takes the device OUT of its stock (loose spare)
    resp = await client.patch(f"/dcim/devices/{dev_b['id']}", json={
        "stock_id": None}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["stock_id"] is None
    # ...and it can go back in
    resp = await client.patch(f"/dcim/devices/{dev_b['id']}", json={
        "stock_id": b["stock"]["id"]}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["stock_id"] == b["stock"]["id"]


async def test_delete_stock_and_rack_loosen_devices(client: AsyncClient):
    auth = await _admin_auth(client)
    w = await _world(client, auth)
    a = w["A"]

    dev = (await client.post("/dcim/devices", json={
        "device_model_id": a["dmodel"]["id"], "hostname": "spare-x",
        "stock_id": a["stock"]["id"]}, headers=auth)).json()

    # delete the stock -> device becomes a loose spare
    resp = await client.delete(f"/dcim/stocks/{a['stock']['id']}", headers=auth)
    assert resp.status_code == 204
    got = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert got["stock_id"] is None and got["status"] == "stock"

    # rack the device, then delete the RACK -> loose spare, stock_id NULL
    # (a rack with devices inside cannot be deleted: 409 — unrack first)
    resp = await client.patch(f"/dcim/devices/{dev['id']}", json={
        "rack_id": a["rack"]["id"], "rack_position_start": 5}, headers=auth)
    assert resp.status_code == 200
    resp = await client.delete(f"/dcim/racks/{a['rack']['id']}", headers=auth)
    assert resp.status_code == 409
    resp = await client.patch(f"/dcim/devices/{dev['id']}", json={
        "rack_id": None, "rack_position_start": None}, headers=auth)
    assert resp.status_code == 200
    resp = await client.delete(f"/dcim/racks/{a['rack']['id']}", headers=auth)
    assert resp.status_code == 204
    got = (await client.get(f"/dcim/devices/{dev['id']}", headers=auth)).json()
    assert got["rack_id"] is None and got["stock_id"] is None
    assert got["status"] == "stock"
