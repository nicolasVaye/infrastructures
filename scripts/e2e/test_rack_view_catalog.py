"""Rack view: the available-hardware catalog assigns devices by click.

v8.x: the rack view is the 'equip' MIDDLE-PANE mode of /dcim/sites (no
more modal dialog — the dns button was removed from the rack props card).
open_equip() selects the room + rack rows and clicks the 'Équiper' toggle.
Verifies the v7.92 flow:
1. The pane shows the front/rear elevation AND the stock catalog as the
   SAME 3 cards as the stock view (own-room stocks / other site stocks /
   loose spares), each with a table of device rows.
2. Clicking a device row PATCHes the device into the first U that fits
   its height (rack_id + position + status=active).
3. The elevation re-renders: the row leaves the cards (it is now a
   RACKED BLOCK — see the pitfall note in _e2e.py: racked blocks are
   cursor:grab too, only the "U<start>-<end>" label distinguishes them)
   and the tree grows its occupancy dot.
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, login_token, nav,
                  open_admin, open_equip, free_spot, room_with_dims)


def test(page) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-view", "x_m": sx, "y_m": sy})
    dev = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"],
        "hostname": "zz-catalog", "status": "stock"})
    dev2 = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"],
        "hostname": "zz-dnd2", "status": "stock"})
    try:
        check("equip pane opens for zz-view (room+rack rows + Équiper toggle)",
              open_equip(page, room["name"], "zz-view"), True)

        def row_in_cards(name: str) -> int:
            """v8.x: the catalog is the 3 stock CARDS (tables) — count the
            draggable device rows containing our hostname (racked blocks
            carry data-u-start instead, so they never match)."""
            return page.evaluate("""(name) => [...document.querySelectorAll(
                    '.plan-space .rack-equip .stock-cards '
                    + 'tbody tr:has(.dcim-drag-dev)')]
                .filter(r => r.textContent.includes(name)).length""",
                                name)

        dlg = page.evaluate("""() => {
            const d = document.querySelector('.plan-space .rack-equip');
            return {title: d ? d.querySelector('.section-title').textContent
                            : null,
                    hasCatalog: d ? d.innerText.includes('zz-catalog')
                                  : null,
                    noDialog: !document.querySelector('.q-dialog')};
        }""")
        check("rack view opens for zz-view in the pane", dlg["title"], "zz-view")
        check("no modal dialog anymore", dlg["noDialog"], True)
        check("device row in the stock cards while in stock",
              row_in_cards("zz-catalog"), 1)
        check("catalog visible in the view", dlg["hasCatalog"], True)
        # Click the device row: the device must land in the first free U.
        page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.plan-space .rack-equip .stock-cards '
                + 'tbody tr:has(.dcim-drag-dev)')]
                .find(r => r.textContent.includes('zz-catalog'));
            if (tr) tr.dispatchEvent(new MouseEvent('click',
                                                    {bubbles: true}));
        }""")
        sleep(2.5)
        d2 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("device racked by the row click",
              (d2.get("rack_id"), d2.get("rack_position_start"),
               d2["status"]), (rack["id"], 1, "active"))
        check("device row left the stock cards", row_in_cards("zz-catalog"), 0)

        # v8.x: DnD from a stock-card row onto a free U slot racks the
        # device there (dragstart on the draggable CELL sets the drag
        # state server-side + data-rack-h client-side for the footprint)
        page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.plan-space .rack-equip .stock-cards '
                + 'tbody tr:has(.dcim-drag-dev)')]
                .find(r => r.textContent.includes('zz-dnd2'));
            const cell = tr && tr.querySelector('td.dcim-drag-dev');
            if (cell) cell.dispatchEvent(new DragEvent('dragstart',
                {bubbles: true, cancelable: true}));
            const slot = document.querySelector(
                '.rack-equip .rack-u-slot[data-u="5"]');
            if (slot) {
                slot.dispatchEvent(new DragEvent('dragover',
                    {bubbles: true, cancelable: true}));
                slot.dispatchEvent(new DragEvent('drop',
                    {bubbles: true, cancelable: true}));
            }
            document.dispatchEvent(new DragEvent('dragend',
                {bubbles: true, cancelable: true}));
        }""")
        sleep(2.5)
        d3 = api("GET", f"/dcim/devices/{dev2['id']}", tok=tok)
        # pre-existing DnD semantics (unchanged): the dropped U becomes the
        # TOP of the footprint, clamped — with a 2U model dropped on U5 the
        # start U is 4 — and the status is left as-is ('stock')
        h = dev_model.get("height_u") or 1
        expect_start = max(1, min(5 - h + 1, 42 - h + 1))
        check("device racked by DnD row -> U slot 5 (clamped start)",
              (d3.get("rack_id"), d3.get("rack_position_start")),
              (rack["id"], expect_start))
        page.wait_for_timeout(2500)
        dot = page.evaluate("""(name) => {
            const rows = [...document.querySelectorAll(
                '.racks-tree-box .dcim-table tbody tr')];
            const tr = rows.find(r => r.textContent.includes(name));
            return tr ? !!tr.querySelector(
                'span[style*="rgb(34, 197, 94)"]') : null;
        }""", "zz-view")
        check("tree dot after assignment (SSE)", dot, True)
    finally:
        api("DELETE", f"/dcim/devices/{dev['id']}", tok=tok)
        api("DELETE", f"/dcim/devices/{dev2['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
