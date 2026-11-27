"""Rack view: drag a RACKED device onto the STOCK zone to unrack it.

The assignment window (rack elevation + stock catalog) now has the
stock zone as a DROP TARGET: dragging a racked block from the elevation
onto the stock zone PATCHes the device with rack_id=None, position
cleared and status='stock' — the block leaves the elevation and a chip
appears in the stock zone. Dropping a STOCK chip onto the stock zone is
a no-op (dragged['racked'] is False).

Steps:
1. API: create a stock device in a dimensioned room's rack, rack it at U1.
2. Open the rack view (tree -> room -> rack row -> dns button in the
   rack card), the block is visible in the elevation.
3. Synthetic DnD: dragstart on the block, dragover+drop on
   .stock-drop-zone -> device unracked (API), chip back in stock,
   localized toast.
4. Negative: drop a STOCK chip on the stock zone -> nothing changes.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_unrack.py
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, free_spot, login_token, nav,
                  open_admin, room_with_dims, run)


def _open_rack_view(page, room, rack):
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


def test(page, errors) -> None:
    tok = login_token()
    # The test creates its OWN empty rack (free spot): reusing an existing
    # rack 409s on U1 in CI — the seeded racks (A01...) already hold
    # devices there.
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-unrack-rack", "x_m": sx, "y_m": sy})
    dev = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"],
        "hostname": "zz-unrack", "status": "stock"})
    try:
        api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok, payload={
            "rack_id": rack["id"], "rack_position_start": 1,
            "status": "active"})
        d0 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("device racked at U1", (d0["rack_id"], d0["rack_position_start"]),
              (rack["id"], 1))

        _open_rack_view(page, room, rack)
        dlg = page.evaluate("""() => [...document.querySelectorAll('.q-dialog')]
            .map(d => d.innerText.slice(0, 40))""")
        check("rack view dialog open", any(rack["name"] in x for x in dlg),
              True)
        # an elevation BLOCK carries data-u-start (a stock chip only has
        # data-search + a bare '<n>U' label) — use the attribute to tell
        # them apart
        block = page.evaluate("""() => {
            const blocks = [...document.querySelectorAll(
                '.q-dialog div[data-u-start]')];
            return blocks.some(b => b.innerText.includes('zz-unrack'));
        }""")
        check("racked block visible in the elevation", block, True)
        check("stock drop zone present in the dialog", page.evaluate(
            "() => !!document.querySelector('.q-dialog .stock-drop-zone')"),
            True)

        # synthetic DnD: dragstart on the block, drop on the stock zone
        page.evaluate("""() => {
            const block = [...document.querySelectorAll(
                '.q-dialog div[data-u-start]')]
                .find(b => b.innerText.includes('zz-unrack'));
            block.dispatchEvent(new Event('dragstart', {bubbles: true}));
            const zone = document.querySelector(
                '.q-dialog .stock-drop-zone');
            zone.dispatchEvent(new Event('dragover', {bubbles: true,
                                                      cancelable: true}));
            zone.dispatchEvent(new Event('drop', {bubbles: true,
                                                  cancelable: true}));
        }""")
        time.sleep(2.5)
        d1 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("device unracked (rack_id/position cleared)",
              (d1["rack_id"], d1["rack_position_start"]), (None, None))
        check("device back to status 'stock'", d1["status"], "stock")
        toast = page.evaluate("""() => [...document.querySelectorAll('.toast')]
            .some(x => x.innerText.includes('déracké'))""")
        check("localized 'unracked' toast", toast, True)
        chip = page.evaluate("""() => {
            const z = document.querySelector('.q-dialog .stock-drop-zone');
            return z ? z.innerText.includes('zz-unrack') : false;
        }""")
        check("chip back in the stock zone", chip, True)
        block2 = page.evaluate("""() => {
            const blocks = [...document.querySelectorAll(
                '.q-dialog div[draggable="true"]')];
            return blocks.some(b => b.innerText.includes('zz-unrack')
                                   && /U\\d+-\\d+/.test(b.innerText));
        }""")
        check("block gone from the elevation", block2, False)

        # negative: dragging a STOCK chip onto the stock zone is a no-op
        page.evaluate("""() => {
            const chip = [...document.querySelectorAll(
                '.q-dialog .stock-drop-zone div[draggable="true"]')]
                .find(b => b.innerText.includes('zz-unrack'));
            if (chip) chip.dispatchEvent(
                new Event('dragstart', {bubbles: true}));
            const zone = document.querySelector(
                '.q-dialog .stock-drop-zone');
            zone.dispatchEvent(new Event('drop', {bubbles: true,
                                                  cancelable: true}));
        }""")
        time.sleep(2.0)
        d2 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("stock chip dropped on stock: still unracked, no error",
              (d2["rack_id"], d2["status"]), (None, "stock"))

        check("no JS page errors", errors == [])
    finally:
        api("DELETE", f"/dcim/devices/{dev['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    run(test)
