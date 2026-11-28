"""Rack view (equip pane): drag a RACKED device onto a stock card to
unrack it.

v8.x: the equip pane's stock zone is the SAME 3 stock cards as the stock
view, and each card is a DROP TARGET: dragging a racked block from the
elevation onto the loose-spares card PATCHes the device with
rack_id=None, position cleared and status='stock' — the block leaves
the elevation and a device row appears in the card. Dropping a stock row
back on its own card is a no-op (same stock_id).

Steps:
1. API: create a stock device in a dimensioned room's rack, rack it at U1.
2. Open the equip pane (room + rack rows + Équiper toggle); the block is
   visible in the elevation.
3. Synthetic DnD: dragstart on the block, dragover+drop on the loose
   card -> device unracked (API), row back in the cards, localized toast.
4. Negative: drop a stock row on the loose card -> nothing changes.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_unrack.py
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import (api, check, free_spot, login_token, open_equip,
                  room_with_dims, run)


def _open_rack_view(page, room, rack):
    # v8.x: the rack view is the 'equip' middle-pane mode (no more dialog)
    open_equip(page, room["name"], rack["name"])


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
        pane = page.evaluate("""() => {
            const p = document.querySelector(
                '.plan-space .rack-equip .stock-cards');
            return p ? p.innerText.slice(0, 40) : null;
        }""")
        check("equip pane stock cards open", bool(pane), True)
        # an elevation BLOCK carries data-u-start (a stock-card row is a
        # <tr>, not a div) — use the attribute to tell them apart. NB: a
        # block WITH a device image has no text (v8.x image-only blocks),
        # so we do NOT match on the hostname inside the block.
        block = page.evaluate("""() => {
            const blocks = [...document.querySelectorAll(
                '.plan-space .rack-equip div[data-u-start]')];
            return blocks.some(b => b.getAttribute('data-u-start') === '1');
        }""")
        check("racked block visible in the elevation (U1)", block, True)
        check("loose-spares card present as drop target", page.evaluate(
            "() => !!document.querySelector("
            "'.rack-equip .stock-card-loose.stock-drop-target')"),
            True)

        # synthetic DnD: dragstart on the block, drop on the loose card
        page.evaluate("""() => {
            const block = document.querySelector(
                '.plan-space .rack-equip div[data-u-start="1"]');
            block.dispatchEvent(new Event('dragstart', {bubbles: true}));
            const card = document.querySelector(
                '.rack-equip .stock-card-loose');
            card.dispatchEvent(new Event('dragover', {bubbles: true,
                                                      cancelable: true}));
            card.dispatchEvent(new Event('drop', {bubbles: true,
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
        row = page.evaluate("""() => {
            const z = document.querySelector(
                '.plan-space .rack-equip .stock-cards');
            return z ? z.innerText.includes('zz-unrack') : false;
        }""")
        check("device row back in the stock cards", row, True)
        block2 = page.evaluate("""() => {
            return !!document.querySelector(
                '.plan-space .rack-equip div[data-u-start]');
        }""")
        check("block gone from the elevation", block2, False)

        # negative: dragging a stock row back onto the LOOSE card is a
        # no-op (it is already loose — same target)
        page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.rack-equip .stock-cards tbody tr:has(.dcim-drag-dev)')]
                .find(r => r.textContent.includes('zz-unrack'));
            // the dragstart listener lives on the draggable CELL (q-td)
            const cell = tr && tr.querySelector('td.dcim-drag-dev');
            if (cell) cell.dispatchEvent(
                new Event('dragstart', {bubbles: true}));
            const card = document.querySelector(
                '.rack-equip .stock-card-loose');
            card.dispatchEvent(new Event('drop', {bubbles: true,
                                                  cancelable: true}));
        }""")
        time.sleep(2.0)
        d2 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("stock row dropped on the loose card: still unracked, "
              "no error", (d2["rack_id"], d2["status"]), (None, "stock"))

        check("no JS page errors", errors == [])
    finally:
        api("DELETE", f"/dcim/devices/{dev['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    run(test)
