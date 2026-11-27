"""Named stocks: room-attached stocks + the same-site racking rule.

Backend contract (covered by backend/tests/test_stocks.py, exercised
here end-to-end):
- POST /dcim/stocks {room_id, name}; GET /dcim/stocks?room_id= returns
  device_count; DELETE frees the devices (loose spares).
- A device with stock_id lives in that stock (status forced to 'stock').
- Racking a device from a stock of ANOTHER site -> 422; same site -> ok
  and stock_id is cleared. Unracking can target a stock of the room's
  own site.

UI contract:
- The room property card (right panel, /dcim/sites) lists the room's
  stocks with device counts; admin can add/delete from the panel.
- The rack view's stock zone shows only the devices of the stocks of
  the rack's room's SITE (+ loose spares) — a stock of another site is
  not listed (and the backend rejects it anyway).
- /dcim/devices has a Stock column.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_stocks.py
"""

import time
import urllib.error

from playwright.sync_api import sync_playwright

from _e2e import (api, check, cleanup_delete, click_tree_row, free_spot,
                  login_token, nav, room_with_dims, run)


def _open_rack_view(page, room, rack) -> None:
    nav(page, "/dcim/sites")
    click_tree_row(page, room["name"], wait=15.0)
    click_tree_row(page, rack["name"], wait=15.0)
    page.evaluate("""() => {
        const cards = [...document.querySelectorAll('.card.p-3')];
        const c = cards[cards.length - 1];
        const btn = [...c.querySelectorAll('button')].find(
            x => x.querySelector('.q-icon')
               && x.querySelector('.q-icon').textContent === 'dns');
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(2.0)


def _stock_zone_text(page) -> str:
    return page.evaluate("""() => {
        const z = document.querySelector('.q-dialog .stock-drop-zone');
        return z ? z.innerText : '';
    }""")


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]

    # --- fixtures: same-site rack + stock in `room`, cross-site
    # site/room/rack/stock in a NEW site -----------------------------------
    site_b = api("POST", "/dcim/sites", tok=tok,
                 payload={"name": "zz-site-b"})
    room_b = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": site_b["id"], "name": "zz-room-b", "kind": "room",
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.0})
    sx_b, sy_b = free_spot(tok, room_b, rack_model)
    rack_b = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room_b["id"], "rack_model_id": rack_model["id"],
        "name": "zz-rack-b", "x_m": sx_b, "y_m": sy_b})
    stock_b = api("POST", "/dcim/stocks", tok=tok,
                  payload={"room_id": room_b["id"], "name": "zz-stock-b"})

    sx_a, sy_a = free_spot(tok, room, rack_model)
    rack_a = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-rack-a", "x_m": sx_a, "y_m": sy_a})
    stock_a = api("POST", "/dcim/stocks", tok=tok,
                  payload={"room_id": room["id"], "name": "zz-stock-a"})

    dev = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-stock-dev",
        "stock_id": stock_a["id"], "status": "stock"})
    dev2 = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-other-site",
        "stock_id": stock_b["id"], "status": "stock"})
    try:
        # -- API: device landed in its stock ------------------------------
        d0 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("device created in stock_a",
              (d0["stock_id"], d0["status"]), (stock_a["id"], "stock"))
        stocks_a = api("GET", f"/dcim/stocks?room_id={room['id']}", tok=tok)
        sa = next(s for s in stocks_a if s["id"] == stock_a["id"])
        check("stock_a device_count = 1", sa["device_count"], 1)

        # -- API: cross-site racking is refused (422) ----------------------
        try:
            api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok, payload={
                "rack_id": rack_b["id"], "rack_position_start": 1,
                "status": "active"})
            check("cross-site rack -> 422", "no error", "HTTP 422")
        except urllib.error.HTTPError as exc:
            check("cross-site rack -> 422", exc.code, 422)
            check("422 mentions the site rule",
                  "another site" in exc.read().decode("utf-8", "replace"),
                  True)

        # -- API: same-site racking works and clears stock_id --------------
        api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok, payload={
            "rack_id": rack_a["id"], "rack_position_start": 1,
            "status": "active"})
        d1 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("same-site rack ok, stock cleared",
              (d1["rack_id"], d1["stock_id"], d1["status"]),
              (rack_a["id"], None, "active"))

        # -- API: unrack back INTO the room's stock ------------------------
        api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok, payload={
            "rack_id": None, "rack_position_start": None,
            "stock_id": stock_a["id"]})
        d2 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("unrack into stock_a",
              (d2["rack_id"], d2["stock_id"], d2["status"]),
              (None, stock_a["id"], "stock"))

        # -- UI: room props panel lists the stock + count -------------------
        # (run() already opened the browser and logged in as admin)
        nav(page, "/dcim/sites")
        check("room row clicked", click_tree_row(page, room["name"],
                                                 wait=15.0), True)
        time.sleep(2.0)
        panel = page.evaluate(
            "() => (document.querySelector('.props-panel') || {})"
            ".innerText || ''")
        check("props panel lists stock zz-stock-a", "zz-stock-a" in panel,
              True)
        check("props panel shows the device count",
              "1 équipement(s)" in panel, True)

        # -- UI: add a stock from the panel (admin) -------------------------
        page.evaluate("""() => {
            const p = document.querySelector('.props-panel');
            const btn = [...p.querySelectorAll('button')].find(
                x => x.querySelector('.q-icon')
                   && x.querySelector('.q-icon').textContent === 'add');
            if (btn) btn.dispatchEvent(new MouseEvent('click',
                                                     {bubbles: true}));
        }""")
        time.sleep(1.0)
        page.locator(".q-dialog input").first.fill("zz-stock-ui")
        page.wait_for_function(
            """() => [...document.querySelectorAll('.q-dialog button')]
                .some(b => !b.disabled
                          && b.className.includes('button-primary'))""",
            timeout=10000)
        page.evaluate("""() => {
            const b = [...document.querySelectorAll('.q-dialog button')]
                .find(x => !x.disabled
                        && x.className.includes('button-primary'));
            b.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(2.0)
        panel2 = page.evaluate(
            "() => (document.querySelector('.props-panel') || {})"
            ".innerText || ''")
        check("stock added from the UI appears in the panel",
              "zz-stock-ui" in panel2, True)
        stock_ui = next(s for s in api("GET", f"/dcim/stocks?room_id={room['id']}",
                                       tok=tok) if s["name"] == "zz-stock-ui")

        # -- UI: rack view stock zone shows same-site stock devices only ----
        _open_rack_view(page, room, rack_a)
        zone = _stock_zone_text(page)
        check("rack view stock zone shows zz-stock-dev",
              "zz-stock-dev" in zone, True)
        check("rack view stock zone hides other-site stock (zz-other-site)",
              "zz-other-site" not in zone, True)
        page.keyboard.press("Escape")
        time.sleep(1.0)

        # -- UI: /dcim/devices stock column ---------------------------------
        nav(page, "/dcim/devices")
        page.wait_for_function(
            """() => [...document.querySelectorAll('.dcim-table tbody tr')]
                .some(r => r.textContent.includes('zz-stock-dev'))""",
            timeout=15000)
        row = page.evaluate("""() => [...document.querySelectorAll(
            '.dcim-table tbody tr')]
            .find(r => r.textContent.includes('zz-stock-dev'))
            .innerText""")
        check("devices table row shows its stock", "zz-stock-a" in row, True)

        check("no JS page errors", errors == [])
    finally:
        cleanup_delete(f"/dcim/devices/{dev['id']}", tok)
        cleanup_delete(f"/dcim/devices/{dev2['id']}", tok)
        cleanup_delete(f"/dcim/racks/{rack_a['id']}", tok)
        cleanup_delete(f"/dcim/racks/{rack_b['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock_a['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock_b['id']}", tok)
        try:
            ui_stocks = api("GET", f"/dcim/stocks?room_id={room['id']}", tok=tok)
            for s in ui_stocks:
                if s["name"] == "zz-stock-ui":
                    cleanup_delete(f"/dcim/stocks/{s['id']}", tok)
        except Exception:
            pass
        cleanup_delete(f"/dcim/rooms/{room_b['id']}", tok)
        cleanup_delete(f"/dcim/sites/{site_b['id']}", tok)


if __name__ == "__main__":
    run(test)
