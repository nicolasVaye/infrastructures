"""Rack view: the available-hardware catalog assigns devices by click.

Opens the rack view dialog (dns button in the rack properties panel) and
verifies the v7.92 flow:
1. The dialog shows the front/rear elevation AND the stock catalog with
   one chip per unassigned device.
2. Clicking a chip PATCHes the device into the first U that fits its
   height (rack_id + position + status=active).
3. The elevation re-renders: the chip leaves the catalog (it is now a
   RACKED BLOCK — see the pitfall note in _e2e.py: racked blocks are
   cursor:grab too, only the "U<start>-<end>" label distinguishes them)
   and the tree grows its occupancy dot.
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, login_token, nav, open_admin, free_spot, room_with_dims)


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
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"], wait=15.0)
        click_tree_row(page, "zz-view", wait=15.0)

        def chip_in_catalog() -> int:
            """Catalog chips containing our hostname (chips carry
            data-search; racked blocks carry data-u-start instead)."""
            return page.evaluate("""(name) => [...document.querySelectorAll(
                    '.q-dialog div[data-search]')]
                .filter(x => x.style.cursor === 'grab'
                    && x.textContent.includes(name)).length""",
                                "zz-catalog")

        page.evaluate("""() => {
            const cards = [...document.querySelectorAll('.card.p-3')];
            const c = cards[cards.length - 1];
            const btn = [...c.querySelectorAll('button')].find(
                x => x.querySelector('.q-icon')
                   && x.querySelector('.q-icon').textContent === 'dns');
            if (btn) btn.dispatchEvent(new MouseEvent('click',
                                                      {bubbles: true}));
        }""")
        sleep(1.5)
        dlg = page.evaluate("""() => {
            const d = document.querySelector('.q-dialog');
            return {title: d ? d.querySelector('.section-title').textContent
                            : null,
                    hasCatalog: d ? d.innerText.includes('zz-catalog')
                                  : null};
        }""")
        check("rack view opens for zz-view", dlg["title"], "zz-view")
        check("chip in catalog while in stock", chip_in_catalog(), 1)
        check("catalog visible in the view", dlg["hasCatalog"], True)
        # Click the chip: the device must land in the first free U.
        page.evaluate("""() => {
            const d = document.querySelector('.q-dialog');
            const chip = [...d.querySelectorAll('div')].find(
                x => x.style.cursor === 'grab'
                    && x.textContent.includes('zz-catalog'));
            if (chip) chip.dispatchEvent(new MouseEvent('click',
                                                        {bubbles: true}));
        }""")
        sleep(2.5)
        d2 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("device racked by the chip click",
              (d2.get("rack_id"), d2.get("rack_position_start"),
               d2["status"]), (rack["id"], 1, "active"))
        check("chip left the catalog", chip_in_catalog(), 0)
        page.keyboard.press("Escape")
        sleep(1.5)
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
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
