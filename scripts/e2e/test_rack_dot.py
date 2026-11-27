"""Rack tree dot: a green dot marks racks that contain at least one device.

Verifies the SSE repaint chain end to end: the dot is rendered by the
racks treeview from live device placements, so a device assigned or
unracked through the API must appear/disappear WITHOUT a page reload
(the dcim_changed event bumps the refresh counter, the guarded refresh
rebuilds the tree).

Steps:
1. Create a rack + a stock device through the API.
2. Open /dcim/racks, expand Salle A1: no dot on the empty rack.
3. PATCH the device into the rack (API): the dot must appear (SSE).
4. PATCH it back to stock: the dot must disappear again.

NOTE: the browser normalizes inline colors, so the dot is matched by its
rgb() computed form, never the '#22c55e' hex literal.
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, login_token, nav,
                  open_admin)


def dot(page, name) -> bool | None:
    """True when the tree row for ``name`` shows the green occupancy dot."""
    return page.evaluate("""(name) => {
        const rows = [...document.querySelectorAll(
            '.racks-tree-box .dcim-table tbody tr')];
        const tr = rows.find(r => r.textContent.includes(name));
        return tr ? !!tr.querySelector('span[style*="rgb(34, 197, 94)"]')
                  : null;
    }""", name)




def _room_with_dims(tok):
    """A room with a 2D plan - the seed's fixture name is NOT hardcoded
    (the dev database renamed it: 'Salle A1' -> 'Datacenter A1')."""
    room = next((r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r.get("width_m") and r.get("length_m")), None)
    assert room is not None, "no dimensioned room in the seed"
    return room


def test(page) -> None:
    tok = login_token()
    room = _room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    # UNPLACED: no x/y — a hardcoded spot conflicted (409 overlap) as
    # soon as the real database evolved away from the pristine seed;
    # the dot is read in the TREE, placement is irrelevant here.
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-dot"})
    dev = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"],
        "hostname": "zz-dotdev", "status": "stock"})
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"])
        check("dot on empty rack", dot(page, "zz-dot"), False)
        # Assign through the API: only the SSE stream can repaint the tree.
        api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok, payload={
            "rack_id": rack["id"], "rack_position_start": 1,
            "status": "active"})
        sleep(3.0)
        check("dot after assignment (SSE)", dot(page, "zz-dot"), True)
        api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok,
            payload={"rack_id": None})
        sleep(3.0)
        check("dot after unrack (SSE)", dot(page, "zz-dot"), False)
    finally:
        api("DELETE", f"/dcim/devices/{dev['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
