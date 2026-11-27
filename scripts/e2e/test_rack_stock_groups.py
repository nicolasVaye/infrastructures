"""Rack view stock zone: stocks GROUPED by name.

The assignment window's stock zone lists, in order:
1. the stocks of the rack's OWN room, expanded, each with its name +
   device count and its device chips;
2. the OTHER stocks of the same site inside a COLLAPSED expansion
   ("Autres stocks du site (n)") — its content is hidden until the
   header is clicked;
3. the loose spares (no stock) under their own header.
A stock of ANOTHER site never appears (backend rejects it too).
Clicking a chip still racks the device on the first free U.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_stock_groups.py
"""

import time

from _e2e import (api, check, cleanup_delete, click_tree_row, free_spot,
                  login_token, nav, room_with_dims, run)


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    # a second room in the SAME site, with its own stock
    room2 = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": room["site_id"], "name": "zz-room2",
        "kind": "room", "width_m": 6.0, "length_m": 8.0, "height_m": 3.0})
    stock_a = api("POST", "/dcim/stocks", tok=tok,
                  payload={"room_id": room["id"], "name": "zz-rackstock-a"})
    stock_b = api("POST", "/dcim/stocks", tok=tok,
                  payload={"room_id": room2["id"], "name": "zz-rackstock-b"})
    dev_a = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-dev-a",
        "stock_id": stock_a["id"], "status": "stock"})
    dev_b = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-dev-b",
        "stock_id": stock_b["id"], "status": "stock"})
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-group-rack", "x_m": sx, "y_m": sy})
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"], wait=15.0)
        click_tree_row(page, rack["name"], wait=15.0)
        page.evaluate("""() => {
            const cards = [...document.querySelectorAll('.card.p-3')];
            const c = cards[cards.length - 1];
            const btn = [...c.querySelectorAll('button')].find(
                x => x.querySelector('.q-icon')
                   && x.querySelector('.q-icon').textContent === 'dns');
            if (btn) btn.dispatchEvent(
                new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(2.5)

        def zone() -> str:
            return page.evaluate("""() => {
                const z = document.querySelector(
                    '.q-dialog .stock-drop-zone');
                return z ? z.innerText : '';
            }""")

        z = zone()
        # 1) the rack's own room stock is a named, expanded group
        check("own-room stock group header shown",
              "zz-rackstock-a" in z, True)
        check("own-room stock device listed", "zz-dev-a" in z, True)
        # 2) the other same-site stock is collapsed
        # count-agnostic: other tests of the full suite may leave extra
        # same-site stocks behind — the header is "Autres stocks du site (n)"
        check("other-site-stock expansion header shown",
              "Autres stocks du site (" in z, True)
        exp_state = page.evaluate("""() => {
            const exp = [...document.querySelectorAll(
                '.q-dialog .q-expansion-item')]
                .find(e => e.innerText.includes('Autres stocks'));
            if (!exp) return {found: false};
            const content = exp.querySelector('.q-expansion-item__content');
            return {found: true,
                    open: content
                        ? getComputedStyle(content).display !== 'none'
                        : null};
        }""")
        check("other-stocks expansion found", exp_state.get("found"), True)
        check("other-stocks expansion COLLAPSED initially",
              exp_state.get("open"), False)
        check("collapsed content hidden from the zone text",
              "zz-dev-b" not in z, True)
        # group order: own room stock BEFORE the collapsed others
        check("own-room group before the 'other stocks' expansion",
              0 <= z.find("zz-rackstock-a") < z.find("Autres stocks"),
              True)
        # unfold -> the other stock's devices appear
        page.evaluate("""() => {
            const exp = [...document.querySelectorAll(
                '.q-dialog .q-expansion-item')]
                .find(e => e.innerText.includes('Autres stocks'));
            if (exp) {
                const hdr = exp.querySelector('.q-expansion-item__header')
                         || exp.querySelector('.q-item');
                hdr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            }
        }""")
        time.sleep(1.5)
        z2 = zone()
        check("after unfold, the other stock's name appears",
              "zz-rackstock-b" in z2, True)
        check("after unfold, the other stock's device appears",
              "zz-dev-b" in z2, True)

        # 3) clicking a chip racks the device from its stock
        page.evaluate("""() => {
            const chip = [...document.querySelectorAll(
                '.q-dialog .stock-drop-zone div[draggable="true"]')]
                .find(b => b.innerText.includes('zz-dev-a'));
            if (chip) chip.dispatchEvent(
                new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(2.0)
        d = api("GET", f"/dcim/devices/{dev_a['id']}", tok=tok)
        check("chip click racked the device from its stock",
              (d["rack_id"], d["stock_id"], d["status"]),
              (rack["id"], None, "active"))

        check("no JS page errors", errors == [])
    finally:
        cleanup_delete(f"/dcim/devices/{dev_a['id']}", tok)
        cleanup_delete(f"/dcim/devices/{dev_b['id']}", tok)
        cleanup_delete(f"/dcim/racks/{rack['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock_a['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock_b['id']}", tok)
        cleanup_delete(f"/dcim/rooms/{room2['id']}", tok)


if __name__ == "__main__":
    run(test)
