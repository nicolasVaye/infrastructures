"""No recenter / no re-zoom when the selected object is ALREADY visible (v7.65):

- selecting a ROOM whose pin is already inside the map viewport keeps the
  exact current view (map_view untouched, no flyTo / no pending_fly) —
  asserted by comparing the SCREEN positions of the map labels before and
  after the selection (a pan or a zoom would move them);
- same for selecting a SITE whose whole zone is already visible;
- an object OUTSIDE the viewport still triggers the fly: its label lands
  near the map center afterwards.

The server knows the real viewport size thanks to _MAP_SIZE_JS ->
POST /dcim-map-size -> pref 'dcim-map-size'; _map_visible/_zone_visible
compare Web-Mercator px against the current view.

Fixtures are zz-* created via the API at a spot far from the real
dataset (a room needs explicit lat/lon to sit on the map).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_map_nofly.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, cleanup_delete, click_tree_row, login_token, nav, run  # noqa: E402

LAT, LON = 46.7, 2.4  # rural France, far from any real site

HALO_JS = """() => [...document.querySelectorAll(
    '.leaflet-overlay-pane path[stroke="#ef4444"]:not([stroke-dasharray])')].length"""
FILL_JS = """() => [...document.querySelectorAll(
    '.leaflet-overlay-pane path[stroke="#8b5cf6"]')]
    .some(p => p.getAttribute('fill-opacity') === '0.18')"""
ROOM_LABEL = ".leaflet-tooltip.room-name-label"
SITE_LABEL = ".leaflet-tooltip.site-code-label"


def _label_center(page, sel: str, text: str):
    """Center of the map label tooltip containing ``text``, relative to
    the map container's CENTER: the plan<->map pane switch moves/resizes
    the whole map element on screen without any pan/zoom, so raw viewport
    coords would false-fail."""
    return page.evaluate("""([sel, text]) => {
        const t = [...document.querySelectorAll(sel)]
            .find(x => x.textContent.includes(text));
        const c = document.querySelector('.dcim-map-wrap .leaflet-container');
        if (!t || !c) return null;
        const r = t.getBoundingClientRect();
        const cr = c.getBoundingClientRect();
        // normalize by the container CENTER: the plan<->map pane switch
        // resizes/moves the whole map element (its center shifts) with NO
        // pan/zoom of the view — raw coords would false-fail.
        return {x: r.left + r.width / 2 - (cr.left + cr.width / 2),
                y: r.top + r.height / 2 - (cr.top + cr.height / 2)};
    }""", [sel, text])


def _positions(page) -> dict:
    return {
        "A": _label_center(page, ROOM_LABEL, "zz-flyA"),
        "B": _label_center(page, ROOM_LABEL, "zz-flyB"),
        "S1": _label_center(page, SITE_LABEL, "zz-nofly-s1"),
    }


def _max_shift(p0: dict, p1: dict) -> float:
    """Worst absolute screen shift (px) between two label-position sets."""
    worst = 0.0
    for k, a in (p0 or {}).items():
        b = (p1 or {}).get(k)
        if not a or not b:
            return 999.0
        worst = max(worst, abs(a["x"] - b["x"]), abs(a["y"] - b["y"]))
    return worst


def _toggle_carte(page) -> None:
    page.locator(".plan-space .q-btn-toggle button", has_text="Carte").click()


def _wait_halo(page) -> None:
    page.wait_for_function(
        """() => !!document.querySelector(
            '.leaflet-overlay-pane path[stroke="#ef4444"]')""",
        timeout=15000)


def test(page, errors) -> None:
    tok = login_token()
    s1 = api("POST", "/dcim/sites", tok=tok, payload={"name": "zz-nofly-s1"})
    s2 = api("POST", "/dcim/sites", tok=tok, payload={"name": "zz-nofly-s2"})
    # A and B ~0.004 deg apart (~190 px at z16): both visible singles in
    # the site-1 zone view, far enough apart to tell a recenter apart.
    ra = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": s1["id"], "name": "zz-flyA", "kind": "room",
        "latitude": LAT, "longitude": LON,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    rb = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": s1["id"], "name": "zz-flyB", "kind": "room",
        "latitude": LAT + 0.004, "longitude": LON + 0.004,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    # C far away (~55 km): selecting it MUST fly the map.
    rc = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": s2["id"], "name": "zz-flyC", "kind": "room",
        "latitude": LAT + 0.5, "longitude": LON + 0.5,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    try:
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(1.5)

        # Select site 1 from the tree -> map flies to its zone (A and B
        # end up visible). Wait for the violet fill, then let the fly's
        # moveend land AND _MAP_SIZE_JS report the viewport size.
        check("site1 tree row clicked",
              click_tree_row(page, "zz-nofly-s1", wait=15.0), True)
        page.wait_for_function(FILL_JS, timeout=15000)
        time.sleep(3.0)
        p0 = _positions(page)
        check("labels of A, B and site1 all found after the site fly",
              all(p0.values()), True)

        # Room A is ALREADY visible: selecting it must NOT move the map.
        # (room click -> PLAN pane by pref, so toggle Carte back; the
        # rebuilt map must come back at the very same view)
        check("room zz-flyA row clicked",
              click_tree_row(page, "zz-flyA", wait=15.0), True)
        _toggle_carte(page)
        _wait_halo(page)
        time.sleep(2.0)
        p1 = _positions(page)
        shift = _max_shift(p0, p1)
        check(f"visible room A selected -> no recenter/re-zoom "
              f"(label shift {shift:.1f}px, expected <= 4)",
              shift <= 4.0, True)

        # Same with room B (the other end of the zone).
        check("room zz-flyB row clicked",
              click_tree_row(page, "zz-flyB", wait=15.0), True)
        _toggle_carte(page)
        _wait_halo(page)
        time.sleep(2.0)
        p2 = _positions(page)
        shift = _max_shift(p0, p2)
        check(f"visible room B selected -> no recenter/re-zoom "
              f"(label shift {shift:.1f}px, expected <= 4)",
              shift <= 4.0, True)

        # Re-select the SITE while its whole zone is visible: no fly.
        check("site1 tree row clicked again",
              click_tree_row(page, "zz-nofly-s1", wait=15.0), True)
        page.wait_for_function(FILL_JS, timeout=15000)
        time.sleep(2.0)
        p3 = _positions(page)
        shift = _max_shift(p0, p3)
        check(f"site with zone visible selected -> no recenter/re-zoom "
              f"(label shift {shift:.1f}px, expected <= 4)",
              shift <= 4.0, True)
        check("site selected -> room halo gone", page.evaluate(HALO_JS), 0)

        # Room C is OFF-SCREEN: selecting it MUST fly the map to it.
        check("room zz-flyC row clicked",
              click_tree_row(page, "zz-flyC", wait=15.0), True)
        _toggle_carte(page)
        _wait_halo(page)
        time.sleep(3.0)  # fly animation
        c = _label_center(page, ROOM_LABEL, "zz-flyC")  # center-relative
        check("far room C label found after the fly", c is not None, True)
        if c:
            d = (c["x"] ** 2 + c["y"] ** 2) ** 0.5
            check(f"off-screen room C -> map DID fly to it "
                  f"(label {d:.0f}px from map center, expected <= 140)",
                  d <= 140.0, True)
        check("no JS page errors", errors == [])
    finally:
        for r in (ra, rb, rc):
            cleanup_delete(f"/dcim/rooms/{r['id']}", tok)
        cleanup_delete(f"/dcim/sites/{s1['id']}", tok)
        cleanup_delete(f"/dcim/sites/{s2['id']}", tok)


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
