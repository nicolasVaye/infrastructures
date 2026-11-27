#!/usr/bin/env python3
"""Seed the DCIM layer with a realistic example dataset.

Goal: let you load data as it would come out of real offers and CHECK IN
PRACTICE that the model covers your business cases (see AGENTS.md §7):
operator-owned racks, colocation (client hardware in rented space),
mixed ownership inside one rack, model catalog + clone, attachments.

Usage (stack must be up, e.g. `make up`):
  python3 scripts/seed_dcim_example.py            # backend on 127.0.0.1:8000
  SEED_BASE=http://127.0.0.1:8000 SEED_USER=admin SEED_PASSWORD=... \
      python3 scripts/seed_dcim_example.py
  make seed-dcim                                  # same, via the Makefile

Idempotent-ish: existing sites with the same code are reused; set
SEED_RESET=1 to DELETE the created sites first (cascades rooms/racks via
the API is not implemented, so reset only wipes sites created by this
script on a fresh DB — prefer running against a disposable dev DB).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("SEED_BASE", "http://127.0.0.1:8000").rstrip("/")
USER = os.environ.get("SEED_USER", "admin")
PASSWORD = os.environ.get("SEED_PASSWORD", "")

TOKEN: str | None = None


def call(method: str, path: str, body: dict | None = None,
         expect: tuple[int, ...] = (200, 201)) -> dict | list:
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        if e.code in expect:
            return json.loads(detail or "null")
        print(f"  !! {method} {path} -> {e.code}: {detail}", file=sys.stderr)
        if e.code == 403 and "Two-factor required" in detail:
            print("  !! The stack runs with ADMIN_2FA_REQUIRED=1 and the admin"
                  " account has no TOTP: set ADMIN_2FA_REQUIRED=0 in .env"
                  " (local/CI mode) and restart the backend.",
                  file=sys.stderr)
        raise SystemExit(1) from None
    return data


def login() -> None:
    global TOKEN
    data = call("POST", "/auth/login",
                {"username": USER, "password": PASSWORD}, expect=(200,))
    TOKEN = data["access_token"]
    print(f"logged in as {USER}")


def main() -> None:
    if not PASSWORD:
        print("SEED_PASSWORD required (admin password of the running stack).",
              file=sys.stderr)
        raise SystemExit(2)
    login()

    # -- sites ---------------------------------------------------------------
    sites = call("GET", "/dcim/sites")
    site = next((s for s in sites if s.get("name") == "DC Lyon Est"), None)
    if site is None:
        site = call("POST", "/dcim/sites", {"name": "DC Lyon Est"})
        print(f"site created: {site['name']} (#{site['id']})")
    else:
        print(f"site reused: {site['name']} (#{site['id']})")

    rooms = call("GET", f"/dcim/rooms?site_id={site['id']}")
    room = next((r for r in rooms if r["name"] == "Salle A1"), None)
    if room is None:
        # Rectangular footprint: the 2D PLAN renders for this room (and
        # the E2E scenarios place racks on it) — a room without dims
        # shows the "describe the room" card instead.
        # The ROOM carries the physical address (v8.24): the backend
        # geocodes it to pin the room on /dcim/sites's map.
        room = call("POST", "/dcim/rooms", {"site_id": site["id"],
                                            "name": "Salle A1",
                                            "kind": "datacenter",
                                            "address": "ZAC des Serveurs, 69100 Villeurbanne",
                                            "width_m": 8.0,
                                            "length_m": 12.0,
                                            "height_m": 3.2})
        print(f"room created: {room['name']}")
    dc_room = call("POST", "/dcim/rooms", {"site_id": site["id"],
                                           "name": "Local Technique 2",
                                           "kind": "room",
                                           "width_m": 4.0,
                                           "length_m": 5.0,
                                           "height_m": 2.8})
    print(f"room created: {dc_room['name']}")

    # -- named stocks (one per room) --------------------------------------------
    stocks = call("GET", "/dcim/stocks")
    for rm in (room, dc_room):
        if not any(st["room_id"] == rm["id"] for st in stocks):
            call("POST", "/dcim/stocks",
                 {"room_id": rm["id"], "name": "Stock principal"})
            print(f"stock created in {rm['name']}")

    # -- rack model catalog ----------------------------------------------------
    rack_models = call("GET", "/dcim/rack-models")
    by_name = {m["model_name"]: m for m in rack_models}
    if "Rittal XR 42U" not in by_name:
        by_name["Rittal XR 42U"] = call("POST", "/dcim/rack-models", {
            "brand": "Rittal", "model_name": "Rittal XR 42U", "u_size": 42,
            "width_mm": 600, "depth_mm": 1200, "power_feeds": 2,
            "door_lock": True, "specs": {"max_weight_kg": 1500}})
    # clone + modify: the 48U variant inherits everything, only the name changes.
    if "Rittal XR 48U" not in by_name:
        by_name["Rittal XR 48U"] = call(
            "POST", f"/dcim/rack-models/{by_name['Rittal XR 42U']['id']}/clone",
            {"model_name": "Rittal XR 48U"})
        print("rack model cloned: Rittal XR 42U -> Rittal XR 48U")

    # -- device model catalog ---------------------------------------------------
    device_models = call("GET", "/dcim/device-models")
    dmodels = {m["model_name"]: m for m in device_models}
    catalog = [
        {"category": "server", "brand": "Dell", "model_name": "PowerEdge R760",
         "height_u": 2, "power_supplies": 2, "psu_watts": 1400,
         "specs": {"cpu": "2x Xeon Gold", "nvme_slots": 16}},
        {"category": "server", "brand": "HPE", "model_name": "ProLiant DL380 Gen11",
         "height_u": 1, "power_supplies": 2, "psu_watts": 800},
        {"category": "switch", "brand": "Cisco", "model_name": "Catalyst 9300-48P",
         "height_u": 1, "power_supplies": 2, "psu_watts": 715,
         "specs": {"ports": "48x 1/2.5/5/10GBase-T", "poe": True}},
        {"category": "storage", "brand": "NetApp", "model_name": "AFF A400",
         "height_u": 4, "power_supplies": 4, "psu_watts": 850},
        {"category": "patchpanel", "brand": "Rittal", "model_name": "LC Panel 24",
         "height_u": 1, "specs": {"fibers": "24x LC duplex"}},
    ]
    for spec in catalog:
        if spec["model_name"] not in dmodels:
            dmodels[spec["model_name"]] = call("POST", "/dcim/device-models", spec)
    # clone + modify: the R760 from a tenant hardware contract.
    if "PowerEdge R760 (tenant variant)" not in dmodels:
        dmodels["PowerEdge R760 (tenant variant)"] = call(
            "POST", f"/dcim/device-models/{dmodels['PowerEdge R760']['id']}/clone",
            {"model_name": "PowerEdge R760 (tenant variant)"})
    print(f"catalog: {len(by_name)} rack models, {len(dmodels)} device models")

    # -- racks ----------------------------------------------------------------
    racks = call("GET", f"/dcim/racks?room_id={room['id']}")
    r42 = by_name["Rittal XR 42U"]["id"]
    r48 = by_name["Rittal XR 48U"]["id"]
    a01 = next((r for r in racks if r["name"] == "A01"), None) or call(
        "POST", "/dcim/racks", {"room_id": room["id"], "rack_model_id": r42,
                                "name": "A01",
                                "acquisition_cost": 3500.0})
    a02 = call("POST", "/dcim/racks", {
        "room_id": room["id"], "rack_model_id": r48, "name": "A02",
        "acquisition_cost": 4200.0})
    # Colocation cage: the rack itself belongs to the operator, but space is
    # rented — the tenant-owned devices inside carry the convention.
    cage = call("POST", "/dcim/racks", {
        "room_id": room["id"], "rack_model_id": r42, "name": "CAGE-CLIENT-7",
        "owner_type": "tenant", "owner_tenant_id": 7,
        "acquisition_cost": 3500.0})
    lt2 = call("POST", "/dcim/racks", {
        "room_id": dc_room["id"], "rack_model_id": r42, "name": "NET-LT2",
        "owner_type": "operator"})
    print(f"racks: A01 #{a01['id']}, A02 #{a02['id']}, "
          f"CAGE-CLIENT-7 #{cage['id']}, NET-LT2 #{lt2['id']}")

    # -- devices ----------------------------------------------------------------
    def dev(model_name, hostname, rack, u, **extra):
        return call("POST", "/dcim/devices", {
            "device_model_id": dmodels[model_name]["id"], "hostname": hostname,
            "rack_id": rack["id"], "rack_position_start": u, **extra})

    # A01: operator core compute block
    sw_core = dev("Catalyst 9300-48P", "sw-core-01", a01, 1)
    dev("PowerEdge R760", "esxi-01", a01, 3, acquisition_cost=18500.0)
    dev("PowerEdge R760", "esxi-02", a01, 5, acquisition_cost=18500.0)
    dev("PowerEdge R760", "esxi-03", a01, 7, acquisition_cost=18500.0)
    dev("AFF A400", "netapp-a400", a01, 20, acquisition_cost=92000.0)

    # A02: mixed — operator spine + client storage (colocation)
    dev("Catalyst 9300-48P", "sw-spine-01", a02, 1)
    dev("PowerEdge R760 (tenant variant)", "client-db-01", a02, 3,
        owner_type="tenant", owner_tenant_id=7)
    dev("PowerEdge R760 (tenant variant)", "client-db-02", a02, 5,
        owner_type="tenant", owner_tenant_id=7)

    # CAGE-CLIENT-7: pure colocation (all tenant hardware)
    dev("PowerEdge R760 (tenant variant)", "client-fw-01", cage, 1,
        owner_type="tenant", owner_tenant_id=7)
    dev("ProLiant DL380 Gen11", "client-veeam", cage, 3,
        owner_type="tenant", owner_tenant_id=7)

    # NET-LT2: operator networking room (patch panels + switch, no server)
    dev("LC Panel 24", "pp-lt2-01", lt2, 1)
    dev("LC Panel 24", "pp-lt2-02", lt2, 2)
    dev("Catalyst 9300-48P", "sw-lt2-01", lt2, 4)

    # A spare device in stock: racked_id None, status 'stock'.
    call("POST", "/dcim/devices", {
        "device_model_id": dmodels["ProLiant DL380 Gen11"]["id"],
        "hostname": "spare-dl380-01", "serial": "CZJ8280XYZ",
        "status": "stock", "acquisition_cost": 7200.0})
    print("devices racked in A01, A02 (mixed ownership), CAGE-CLIENT-7, "
          "NET-LT2 + 1 spare in stock")

    # -- attachments ------------------------------------------------------------
    call("POST", "/dcim/attachments", {
        "entity_type": "rack", "entity_id": a01["id"], "kind": "quote",
        "filename": "devis-baie-A01.txt", "mime": "text/plain",
        "data": "UERJTSBCQUlFUyBBMDE="})
    call("POST", "/dcim/attachments", {
        "entity_type": "device", "entity_id": sw_core["id"], "kind": "maintenance",
        "filename": "contrat-maintenance-cisco.txt", "mime": "text/plain",
        "data": "TWFpbnRlbmFuY2UgQ2lzY28="})
    print("attachments: devis baie A01, contrat maintenance switch")

    # -- sanity ----------------------------------------------------------------
    for rack in (a01, a02, cage, lt2):
        occ = call("GET", f"/dcim/racks/{rack['id']}/occupancy")
        used = sum(u["end"] - u["start"] + 1 for u in occ["occupied"])
        print(f"occupancy {rack['name']}: {used}/{occ['u_size']}U, "
              f"{len(occ['occupied'])} device(s)")
    print("seed done — open the API (/docs) to explore, or build the Sites page.")


if __name__ == "__main__":
    main()
