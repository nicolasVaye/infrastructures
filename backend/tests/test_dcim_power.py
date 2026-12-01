"""DCIM power phase tests: panels, feeds (A/B per rack), PDU rear devices
and power connections (outlet -> PSU edges), utilization gauge.

SQLite in-process, ASGITransport (the standard project fixture pattern —
same fixtures as test_dcim.py).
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


async def _seed(client: AsyncClient, auth: dict) -> dict:
    """site → room → rack model (2 feeds) → rack → pdu model (6 outlets)
    → server model (2 PSU x 500 W) → panel → feeds A/B → rear PDUs left/right
    → one front server racked at U10."""
    r = await client.post("/dcim/sites", json={"name": "DC Power"}, headers=auth)
    assert r.status_code == 201, r.text
    site_id = r.json()["id"]
    r = await client.post("/dcim/rooms", json={
        "site_id": site_id, "name": "Salle P", "width_m": 8.0, "length_m": 12.0,
        "height_m": 3.2}, headers=auth)
    assert r.status_code == 201
    room_id = r.json()["id"]
    r = await client.post("/dcim/rack-models", json={
        "brand": "Rittal", "model_name": "XR 42U", "u_size": 42,
        "power_feeds": 2}, headers=auth)
    rack_model_id = r.json()["id"]
    r = await client.post("/dcim/racks", json={
        "room_id": room_id, "rack_model_id": rack_model_id, "name": "P01"},
        headers=auth)
    assert r.status_code == 201
    rack_id = r.json()["id"]
    r = await client.post("/dcim/device-models", json={
        "category": "pdu", "brand": "APC", "model_name": "AP8959EU3",
        "height_u": 1, "outlet_count": 6}, headers=auth)
    assert r.status_code == 201, r.text
    pdu_model_id = r.json()["id"]
    r = await client.post("/dcim/device-models", json={
        "category": "server", "brand": "Dell", "model_name": "R760",
        "height_u": 2, "power_supplies": 2, "psu_watts": 500}, headers=auth)
    assert r.status_code == 201
    server_model_id = r.json()["id"]
    r = await client.post("/dcim/power-panels",
                          json={"site_id": site_id, "name": "TGBT-S1"},
                          headers=auth)
    assert r.status_code == 201, r.text
    panel_id = r.json()["id"]
    for side, amps in (("A", 32.0), ("B", 16.0)):
        r = await client.post("/dcim/power-feeds", json={
            "panel_id": panel_id, "rack_id": rack_id, "side": side,
            "voltage": 230, "amperage": amps, "phase": "single",
            "max_utilization": 80}, headers=auth)
        assert r.status_code == 201, r.text
    r = await client.post("/dcim/devices", json={
        "device_model_id": pdu_model_id, "hostname": "pdu-left",
        "rack_id": rack_id, "face": "rear", "side": "left", "feed": "A",
        "status": "active"}, headers=auth)
    assert r.status_code == 201, r.text
    pdu_a = r.json()["id"]
    r = await client.post("/dcim/devices", json={
        "device_model_id": pdu_model_id, "hostname": "pdu-right",
        "rack_id": rack_id, "face": "rear", "side": "right", "feed": "B",
        "status": "active"}, headers=auth)
    assert r.status_code == 201, r.text
    pdu_b = r.json()["id"]
    r = await client.post("/dcim/devices", json={
        "device_model_id": server_model_id, "hostname": "srv-01",
        "rack_id": rack_id, "rack_position_start": 10, "face": "front",
        "status": "active"}, headers=auth)
    assert r.status_code == 201, r.text
    server_id = r.json()["id"]
    return {"site_id": site_id, "room_id": room_id, "rack_id": rack_id,
            "panel_id": panel_id, "pdu_model_id": pdu_model_id,
            "server_model_id": server_model_id, "pdu_a": pdu_a, "pdu_b": pdu_b,
            "server_id": server_id}


async def test_feed_rules(client: AsyncClient):
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    # duplicate (rack, side) → 409
    r = await client.post("/dcim/power-feeds", json={
        "panel_id": seed["panel_id"], "rack_id": seed["rack_id"], "side": "A"},
        headers=auth)
    assert r.status_code == 409, r.text
    # unknown rack → 404
    r = await client.post("/dcim/power-feeds", json={
        "panel_id": seed["panel_id"], "rack_id": 9999, "side": "A"}, headers=auth)
    assert r.status_code == 404
    # panel with feeds cannot be deleted → 409; after deleting feeds → 204
    r = await client.delete(f"/dcim/power-panels/{seed['panel_id']}", headers=auth)
    assert r.status_code == 409
    feeds = (await client.get("/dcim/power-feeds",
                              params={"rack_id": seed["rack_id"]},
                              headers=auth)).json()
    assert {f["side"] for f in feeds} == {"A", "B"}
    for f in feeds:
        # feed A is still feeding pdu-left → 409
        r = await client.delete(f"/dcim/power-feeds/{f['id']}", headers=auth)
        assert r.status_code == 409, r.text
        # unplug the PDUs from that feed, then the feed deletes fine
        r = await client.patch(f"/dcim/devices/{seed['pdu_a'] if f['side'] == 'A' else seed['pdu_b']}",
                               json={"feed": None}, headers=auth)
        assert r.status_code == 200
        r = await client.delete(f"/dcim/power-feeds/{f['id']}", headers=auth)
        assert r.status_code == 204, r.text
    r = await client.delete(f"/dcim/power-panels/{seed['panel_id']}", headers=auth)
    assert r.status_code == 204


async def test_rear_device_rules(client: AsyncClient):
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    # feed on a non-PDU → 422
    r = await client.post("/dcim/devices", json={
        "device_model_id": seed["server_model_id"], "hostname": "x",
        "feed": "A"}, headers=auth)
    assert r.status_code == 422
    # side without rear face → 422
    r = await client.post("/dcim/devices", json={
        "device_model_id": seed["server_model_id"], "hostname": "x",
        "side": "left"}, headers=auth)
    assert r.status_code == 422
    # rear 0U-style PDU needs NO U position (and occupies no U)
    r = await client.post("/dcim/devices", json={
        "device_model_id": seed["pdu_model_id"], "hostname": "pdu-extra",
        "rack_id": seed["rack_id"], "face": "rear", "side": "right",
        "status": "active"}, headers=auth)
    assert r.status_code == 201, r.text
    assert r.json()["rack_position_start"] is None
    occ = (await client.get(f"/dcim/racks/{seed['rack_id']}/occupancy",
                            headers=auth)).json()
    # only the front server occupies U (U10-11); the 3 rear PDUs occupy none
    assert [(o["device_id"], o["start"], o["end"]) for o in occ["occupied"]] \
        == [(seed["server_id"], 10, 11)]
    # a front device at U10 still overlaps the server → 409
    r = await client.post("/dcim/devices", json={
        "device_model_id": seed["server_model_id"], "hostname": "overlap",
        "rack_id": seed["rack_id"], "rack_position_start": 11}, headers=auth)
    assert r.status_code == 409


async def test_power_connection_rules_and_utilization(client: AsyncClient):
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    rack_id = seed["rack_id"]
    body = {"rack_id": rack_id, "pdu_id": seed["pdu_a"], "outlet_index": 1,
            "device_id": seed["server_id"], "psu_index": 1}
    r = await client.post("/dcim/power-connections", json=body, headers=auth)
    assert r.status_code == 201, r.text
    assert r.json()["feed"] == "A"  # denormalized from the PDU
    # same outlet again → 409
    r = await client.post("/dcim/power-connections", json=body, headers=auth)
    assert r.status_code == 409
    # same PSU again (other outlet) → 409
    r = await client.post("/dcim/power-connections", json={
        **body, "outlet_index": 2}, headers=auth)
    assert r.status_code == 409
    # outlet beyond outlet_count → 422
    r = await client.post("/dcim/power-connections", json={
        **body, "outlet_index": 99, "psu_index": 2}, headers=auth)
    assert r.status_code == 422
    # psu beyond power_supplies → 422
    r = await client.post("/dcim/power-connections", json={
        **body, "outlet_index": 3, "psu_index": 9}, headers=auth)
    assert r.status_code == 422
    # non-PDU as pdu_id → 422
    r = await client.post("/dcim/power-connections", json={
        "rack_id": rack_id, "pdu_id": seed["server_id"], "outlet_index": 1,
        "device_id": seed["pdu_a"], "psu_index": 1}, headers=auth)
    assert r.status_code == 422
    # second PSU on feed B (redundancy A/B)
    r = await client.post("/dcim/power-connections", json={
        "rack_id": rack_id, "pdu_id": seed["pdu_b"], "outlet_index": 1,
        "device_id": seed["server_id"], "psu_index": 2}, headers=auth)
    assert r.status_code == 201, r.text

    power = (await client.get(f"/dcim/racks/{rack_id}/power",
                              headers=auth)).json()
    assert {f["side"] for f in power["feeds"]} == {"A", "B"}
    assert power["feeds"][0]["panel_name"] == "TGBT-S1"
    assert {p["device_id"] for p in power["pdus"]} == {seed["pdu_a"], seed["pdu_b"]}
    pdu_a = next(p for p in power["pdus"] if p["device_id"] == seed["pdu_a"])
    assert pdu_a["connected_outlets"] == [1]
    assert pdu_a["outlet_count"] == 6 and pdu_a["side"] == "left"
    assert len(power["connections"]) == 2
    util = {u["side"]: u for u in power["utilization"]}
    # 1 PSU x 500 W on each feed
    assert util["A"]["watts"] == 500 and util["B"]["watts"] == 500
    # capacity = 230 V * amps * 80 %  → A: 5888 W, B: 2944 W
    assert util["A"]["capacity_w"] == 230 * 32.0 * 0.8
    assert util["B"]["capacity_w"] == 230 * 16.0 * 0.8
    assert abs(util["A"]["pct"] - 500 / (230 * 32.0 * 0.8) * 100) < 1e-6

    # delete one link → 204, list shrinks
    conn_id = power["connections"][0]["id"]
    r = await client.delete(f"/dcim/power-connections/{conn_id}", headers=auth)
    assert r.status_code == 204
    conns = (await client.get("/dcim/power-connections",
                              params={"rack_id": rack_id}, headers=auth)).json()
    assert len(conns) == 1


async def test_device_delete_removes_links(client: AsyncClient):
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    r = await client.post("/dcim/power-connections", json={
        "rack_id": seed["rack_id"], "pdu_id": seed["pdu_a"], "outlet_index": 1,
        "device_id": seed["server_id"], "psu_index": 1}, headers=auth)
    assert r.status_code == 201
    # soft-delete the server → its links are hard-deleted
    r = await client.delete(f"/dcim/devices/{seed['server_id']}", headers=auth)
    assert r.status_code == 204
    conns = (await client.get("/dcim/power-connections",
                              params={"rack_id": seed["rack_id"]},
                              headers=auth)).json()
    assert conns == []
    power = (await client.get(f"/dcim/racks/{seed['rack_id']}/power",
                              headers=auth)).json()
    pdu_a = next(p for p in power["pdus"] if p["device_id"] == seed["pdu_a"])
    assert pdu_a["connected_outlets"] == []


async def test_writes_require_admin(client: AsyncClient):
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    # a plain user can READ power but not write
    r = await client.post("/users", json={"username": "bob", "role": "user"},
                          headers=auth)
    assert r.status_code == 201, r.text
    password = r.json().get("password") or r.json().get("initial_password")
    r = await client.post("/auth/login", json={
        "username": "bob", "password": password},
        headers={"X-Client-Label": "pytest"})
    user_auth = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.get(f"/dcim/racks/{seed['rack_id']}/power", headers=user_auth)
    assert r.status_code == 200
    r = await client.post("/dcim/power-connections", json={
        "rack_id": seed["rack_id"], "pdu_id": seed["pdu_a"], "outlet_index": 5,
        "device_id": seed["server_id"], "psu_index": 1}, headers=user_auth)
    assert r.status_code == 403


async def test_max_power_w_roundtrip(client: AsyncClient):
    """max_power_w on racks and devices: create + PATCH, and exposure in
    the /power payload (rack_max_power_w + per-PDU max_power_w)."""
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    rack_id = seed["rack_id"]

    # create a PDU device carrying a max_power_w rating
    r = await client.post("/dcim/devices", json={
        "device_model_id": seed["pdu_model_id"], "hostname": "pdu-rated",
        "rack_id": rack_id, "face": "rear", "side": "left", "feed": "A",
        "status": "active", "max_power_w": 3680}, headers=auth)
    assert r.status_code == 201, r.text
    pdu_id = r.json()["id"]
    assert r.json()["max_power_w"] == 3680

    # PATCH the rack max power
    r = await client.patch(f"/dcim/racks/{rack_id}",
                           json={"max_power_w": 7000}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["max_power_w"] == 7000
    # PATCH the PDU max power
    r = await client.patch(f"/dcim/devices/{pdu_id}",
                           json={"max_power_w": 4000}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["max_power_w"] == 4000
    # negative rejected (ge=0)
    r = await client.patch(f"/dcim/racks/{rack_id}",
                           json={"max_power_w": -5}, headers=auth)
    assert r.status_code == 422

    # /power exposes both
    power = (await client.get(f"/dcim/racks/{rack_id}/power",
                              headers=auth)).json()
    assert power["rack_max_power_w"] == 7000
    pdus = {p["device_id"]: p for p in power["pdus"]}
    assert pdus[pdu_id]["max_power_w"] == 4000
    assert pdus[seed["pdu_a"]]["max_power_w"] is None


async def test_room_kind_removed_and_sources(client: AsyncClient):
    """rooms.kind is gone (a room is always a room); room power sources
    A/B: CRUD, unique (room, side), and the rack /power payload exposes
    them + uses source max_power_w as the feed capacity."""
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    room_id, rack_id = seed["room_id"], seed["rack_id"]

    # kind is not accepted/returned anymore (extra ignored, absent in Out)
    r = await client.post("/dcim/rooms", json={
        "site_id": seed["site_id"], "name": "Salle K", "kind": "datacenter",
        "width_m": 6.0, "length_m": 8.0, "height_m": 3.0}, headers=auth)
    assert r.status_code == 201, r.text
    room2 = r.json()
    assert "kind" not in room2
    r = await client.get(f"/dcim/rooms/{room_id}", headers=auth)
    assert "kind" not in r.json()
    await client.delete(f"/dcim/rooms/{room2['id']}", headers=auth)

    # create source A with a known max power
    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "A", "label": "TGBT ondulé",
        "type": "primary", "supply": "ac", "ups": True,
        "max_power_w": 5000})
    assert r.status_code == 201, r.text
    src_a = r.json()
    assert src_a["ups"] is True and src_a["max_power_w"] == 5000
    # duplicate side A -> 409
    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "A"})
    assert r.status_code == 409
    # bad side -> 422
    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "C"})
    assert r.status_code == 422
    # source B without max power (unknown rating — allowed)
    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "B", "type": "redundant"})
    assert r.status_code == 201
    src_b = r.json()
    assert src_b["max_power_w"] is None and src_b["type"] == "redundant"
    # list filtered by room
    srcs = (await client.get(f"/dcim/room-power-sources?room_id={room_id}",
                             headers=auth)).json()
    assert {s["side"] for s in srcs} == {"A", "B"}
    # patch source A
    r = await client.patch(f"/dcim/room-power-sources/{src_a['id']}",
                           headers=auth,
                           json={"max_power_w": 6000, "label": "TGBT A"})
    assert r.status_code == 200 and r.json()["max_power_w"] == 6000

    # /power exposes the sources; side A capacity = source max (6000),
    # side B capacity falls back to the feed's 230 V x 16 A x 80%
    power = (await client.get(f"/dcim/racks/{rack_id}/power",
                              headers=auth)).json()
    assert {s["side"] for s in power["sources"]} == {"A", "B"}
    util = {u["side"]: u for u in power["utilization"]}
    assert util["A"]["source"]["label"] == "TGBT A"
    assert util["A"]["capacity_w"] == 6000
    assert util["A"]["label"].startswith("TGBT A")
    assert abs(util["B"]["capacity_w"] - (230 * 16 * 0.8)) < 1e-6
    assert util["B"]["source"]["max_power_w"] is None

    # soft delete + restore
    r = await client.delete(f"/dcim/room-power-sources/{src_b['id']}",
                            headers=auth)
    assert r.status_code == 204
    r = await client.get(f"/dcim/room-power-sources?room_id={room_id}",
                         headers=auth)
    assert {s["side"] for s in r.json()} == {"A"}
    r = await client.post(f"/dcim/room-power-sources/{src_b['id']}/restore",
                          headers=auth)
    assert r.status_code == 204
    r = await client.get(f"/dcim/room-power-sources?room_id={room_id}",
                         headers=auth)
    assert {s["side"] for s in r.json()} == {"A", "B"}
    # cleanup
    await client.delete(f"/dcim/room-power-sources/{src_a['id']}",
                        headers=auth)
    await client.delete(f"/dcim/room-power-sources/{src_b['id']}",
                        headers=auth)


async def test_source_recreate_after_soft_delete(client: AsyncClient):
    """A soft-deleted source must NOT block re-creating the same side: the
    (room_id, side) uniqueness is a PARTIAL index (alive rows only) —
    regression test for the plain UniqueConstraint that kept the side
    occupied forever (409 on re-create)."""
    auth = await _admin_auth(client)
    seed = await _seed(client, auth)
    room_id = seed["room_id"]

    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "A", "label": "TGBT v1"})
    assert r.status_code == 201, r.text
    src1 = r.json()
    r = await client.delete(f"/dcim/room-power-sources/{src1['id']}",
                            headers=auth)
    assert r.status_code == 204
    # gone from the list (soft delete is invisible via the API)
    srcs = (await client.get(f"/dcim/room-power-sources?room_id={room_id}",
                             headers=auth)).json()
    assert all(s["side"] != "A" for s in srcs)
    # re-create side A -> must be 201, not 409
    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "A", "label": "TGBT v2"})
    assert r.status_code == 201, r.text
    src2 = r.json()
    assert src2["label"] == "TGBT v2" and src2["id"] != src1["id"]
    # and a duplicate while ALIVE is still rejected
    r = await client.post("/dcim/room-power-sources", headers=auth, json={
        "room_id": room_id, "side": "A"})
    assert r.status_code == 409
    # restore of the soft-deleted one conflicts with the live side A
    # (partial unique index) -> clean 409, the old row stays deleted
    r = await client.post(f"/dcim/room-power-sources/{src1['id']}/restore",
                          headers=auth)
    assert r.status_code == 409
    srcs = (await client.get(f"/dcim/room-power-sources?room_id={room_id}",
                             headers=auth)).json()
    assert sum(1 for s in srcs if s["side"] == "A") == 1
    assert srcs[0]["id"] == src2["id"]
    await client.delete(f"/dcim/room-power-sources/{src2['id']}",
                        headers=auth)
