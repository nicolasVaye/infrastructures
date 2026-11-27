"""Ctrl+Z on the /dcim/sites map: a moved room is restored.

The map move flow (v7.58.1+): Ctrl+click a room pin picks it up (the
moving toast with the fixed id `dcim-move-toast` appears and the cursor
switches to move), a second Ctrl+click drops it at the clicked spot
(PUT /dcim/rooms/{id} with the new coordinates). The undo stack pushes
the PREVIOUS stored coordinates, so Ctrl+Z re-PUTs them.

This test uses REAL mouse events (Playwright mouse, not dispatchEvent):
Leaflet only emits map-click for genuine browser clicks. The test room
is created far from every other room, then selected in the tree so the
map flies to it — after which the marker nearest the map center is
guaranteed to be ours.
"""

import math
from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import api, check, finish, login_token, nav, open_admin

# Somewhere in rural France, far from any real site of the dataset.
LAT, LON = 46.7, 2.4


def _room(tok):
    return next(r for r in api("GET", "/dcim/rooms", tok=tok)
                if r["name"] == "zz-maproom")


def _marker_center(page):
    """Screen position of the leaflet marker closest to the map center."""
    return page.evaluate("""() => {
        const map = document.querySelector('.leaflet-container');
        const mr = map.getBoundingClientRect();
        const cx = mr.left + mr.width / 2, cy = mr.top + mr.height / 2;
        let best = null, bestD = Infinity;
        for (const m of document.querySelectorAll('.leaflet-marker-icon')) {
            const r = m.getBoundingClientRect();
            const d = Math.hypot(r.left + r.width / 2 - cx,
                                 r.top + r.height / 2 - cy);
            if (d < bestD) { bestD = d; best = {
                x: r.left + r.width / 2, y: r.top + r.height / 2}; }
        }
        return best;
    }""")


def _halo_center(page):
    """Screen position of the selection halo (the SOLID circleMarker,
    stroke #ef4444 = SELECTION_COLOR for a room/datacenter — one soft red
    for both kinds since v7.65; the per-pin dashed identity rings are
    REMOVED, so the halo is the only #ef4444 path). Regression guard for
    the NameError that left the stale ring at the room's OLD position
    while the pin had already moved (_redraw_halo was out of scope)."""
    return page.evaluate("""() => {
        const p = document.querySelector(
            '.leaflet-overlay-pane path[stroke="#ef4444"]'
            + ':not([stroke-dasharray])');
        if (!p) return null;
        const r = p.getBoundingClientRect();
        return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    }""")


def _halo_near_pin(page, pin, max_px=60):
    halo = _halo_center(page)
    if halo is None or pin is None:
        return False
    return math.hypot(halo["x"] - pin["x"], halo["y"] - pin["y"]) < max_px


def test(page) -> None:
    tok = login_token()
    # Sites are pure groups (v8.24): name only, no address, no GPS —
    # the ROOM carries the coordinates and physically sits on the map.
    site = api("POST", "/dcim/sites", tok=tok, payload={
        "name": "zz-mapsite"})
    room = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": site["id"], "name": "zz-maproom", "kind": "room",
        "latitude": LAT + 0.001, "longitude": LON + 0.001,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    try:
        nav(page, "/dcim/sites")
        # Selecting the room row flies the map to the room pin.
        page.evaluate("""(name) => {
            const rows = [...document.querySelectorAll('.dcim-table tbody tr')];
            const tr = rows.find(r => r.textContent.includes(name));
            if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""", "zz-maproom")
        sleep(4.0)  # flyTo animation
        # v8 merge: clicking a room row switches the middle pane to its
        # PLAN — this regression test needs the MAP (pin move/undo), so
        # force it back with the Carte/Plan toggle. The room stays
        # selected: the selection ring is still drawn on the map.
        page.locator(".plan-space .q-btn-toggle button",
                     has_text="Carte").click()
        # The map now FLIES to the selected room (pending_fly, same as a
        # site click): wait until the flight is really over — pin and
        # ring present, ring back to its normal size (it explodes while
        # the zoom animates), and the pin's screen position stable across
        # several samples — instead of a fixed sleep (a long fly from a
        # zoomed-out view can exceed it, and a click mid-flight is lost
        # by Leaflet).
        page.wait_for_function("""() => new Promise(res => {
            let last = null, stable = 0;
            const iv = setInterval(() => {
                const map = document.querySelector('.leaflet-container');
                const halo = document.querySelector(
                    '.leaflet-overlay-pane path[stroke="#ef4444"]'
                    + ':not([stroke-dasharray])');
                if (!map || !halo) { last = null; stable = 0; return; }
                const mr = map.getBoundingClientRect();
                const cx = mr.left + mr.width / 2, cy = mr.top + mr.height / 2;
                let bd = Infinity, bx = 0, by = 0;
                for (const m of document.querySelectorAll(
                        '.leaflet-marker-icon')) {
                    const r = m.getBoundingClientRect();
                    const d = Math.hypot(r.left + r.width / 2 - cx,
                                         r.top + r.height / 2 - cy);
                    if (d < bd) { bd = d; bx = r.left + r.width / 2;
                                  by = r.top + r.height / 2; }
                }
                const hr = halo.getBoundingClientRect();
                const key = [Math.round(bx), Math.round(by),
                             Math.round(hr.width)].join(',');
                stable = (key === last) ? stable + 1 : 0;
                last = key;
                if (stable >= 4 && bd < 60 && hr.width < 100) {
                    clearInterval(iv); res(true);
                }
            }, 250);
            setTimeout(() => { clearInterval(iv); res(false); }, 18000);
        })""", timeout=20000)
        sleep(0.5)
        center = _marker_center(page)
        check("room pin found on the map", center is not None, True)
        # Selecting the room draws the orange ring around its pin.
        check("selection ring drawn near the pin",
              _halo_near_pin(page, center), True)
        # Ctrl+click the pin: pick up (moving toast must appear).
        page.keyboard.down("Control")
        page.mouse.click(center["x"], center["y"])
        page.keyboard.up("Control")
        sleep(1.5)
        toast = page.evaluate(
            """() => !![...document.querySelectorAll('.toast')]
                .find(x => x.id === 'dcim-move-toast'
                           || x.innerText.includes('zz-maproom'))""")
        check("moving toast shown on Ctrl+click", toast, True)
        # Ctrl+click ~120 px to the right: drop there.
        page.keyboard.down("Control")
        page.mouse.click(center["x"] + 120, center["y"])
        page.keyboard.up("Control")
        # the drop now reverse-geocodes the new spot before the PUT —
        # poll the API instead of a fixed sleep
        moved = None
        for _ in range(40):
            sleep(0.5)
            moved = _room(tok)
            if moved["latitude"] != room["latitude"] \
                    or moved["longitude"] != room["longitude"]:
                break
        check("room moved (coords changed)",
              (moved["latitude"] != room["latitude"],
               moved["longitude"] != room["longitude"]), (True, True))
        check("address reverse-geocoded on move (follows the pin)",
              bool(moved.get("address")), True)
        # Regression (NameError bug): after the drop the ORANGE RING
        # must sit around the pin's NEW position — it used to stay at
        # the old one (the redraw crashed before reaching the halo).
        sleep(1.5)  # SSE counter -> _redraw_map_layers -> halo
        check("selection ring follows the moved pin",
              _halo_near_pin(page, _marker_center(page)), True)
        # Ctrl+Z: the previous coordinates AND address are restored.
        page.keyboard.press("Control+z")
        undone = None
        for _ in range(20):
            sleep(0.5)
            undone = _room(tok)
            if round(undone["latitude"], 6) == round(room["latitude"], 6):
                break
        check("move undone by Ctrl+Z",
              (round(undone["latitude"], 6), round(undone["longitude"], 6)),
              (round(room["latitude"], 6), round(room["longitude"], 6)))
        # NB: check() treats expected=None as "truthy" — compare plainly
        check("address restored by Ctrl+Z",
              undone.get("address") == room.get("address"), True)
    finally:
        api("DELETE", f"/dcim/rooms/{room['id']}", tok=tok)
        api("DELETE", f"/dcim/sites/{site['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
