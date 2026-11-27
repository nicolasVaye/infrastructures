"""Properties panel: the rack "Elements" counter is live (SSE).

The v7.93 summary card of the rack properties panel shows the number of
devices racked in the selected rack. The counter must follow device
placements made OUTSIDE the browser (direct API calls) with no reload:
the views signature includes the device placements, so the guarded SSE
refresh repaints the panel.
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, free_spot,
                  login_token, nav, open_admin, room_with_dims)


def count_row(page):
    """Value of the 'Elements' row in the rack properties summary card."""
    return page.evaluate("""() => {
        const cards = [...document.querySelectorAll('.card.p-3')];
        const c = cards[cards.length - 1];
        const rows = [...c.querySelectorAll('div')].filter(d =>
            d.children.length === 2
            && d.children[0].classList.contains('text-xs')
            && d.children[0].classList.contains('text-muted'));
        const el = rows.find(r => r.children[0].textContent.trim()
                             === 'Éléments');
        return el ? el.children[1].textContent.trim() : null;
    }""")


def test(page) -> None:
    tok = login_token()
    # Any dimensioned room (CI seed: 'Salle A1' 8.0 x 12.0 m) + a computed
    # FREE spot: hardcoded coords 422 ("rack does not fit the room") on a
    # fresh CI database as soon as they exceed the seeded room dims.
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-count", "x_m": sx, "y_m": sy})
    dev = dev2 = None
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"], wait=15.0)
        click_tree_row(page, "zz-count", wait=15.0)
        check("elements count (empty rack)", count_row(page), "0")
        dev = api("POST", "/dcim/devices", tok=tok, payload={
            "device_model_id": dev_model["id"], "hostname": "zz-c1",
            "rack_id": rack["id"], "rack_position_start": 1})
        dev2 = api("POST", "/dcim/devices", tok=tok, payload={
            "device_model_id": dev_model["id"], "hostname": "zz-c2",
            "rack_id": rack["id"], "rack_position_start": 5})
        sleep(3.0)
        check("elements count (2 assigned, SSE)", count_row(page), "2")
    finally:
        for d in (dev, dev2):
            if d:
                api("DELETE", f"/dcim/devices/{d['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
