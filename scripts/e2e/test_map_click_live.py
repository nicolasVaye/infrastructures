"""Map clicks change the selection WITHOUT rebuilding the Leaflet element (v7.65):

Clicking another object on a LIVE map (room label, site label, empty ground)
must NOT re-create ui.leaflet — a middle_pane.refresh() would re-render the
map, flash grey tiles while they reload, then re-draw every marker. Proxy
assertion: the map container's Leaflet `_leaflet_id` (a fresh stamp per
element) is UNCHANGED across the clicks, exactly one `.leaflet-container`
exists, and the on-screen label positions (relative to the container center)
do not move.

The room-click live path needs the room mode pref = 'map': the test first
selects a room (-> plan by default pref) and clicks the 'Carte' toggle, which
persists dcim-mode-room='map' in the live session (set_ui_pref).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_map_click_live.py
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
LID_JS = """() => {
    const cs = document.querySelectorAll('.dcim-map-wrap .leaflet-container');
    return {n: cs.length, id: cs.length ? cs[0]._leaflet_id : null};
}"""
ROOM_LABEL = ".leaflet-tooltip.room-name-label"
SITE_LABEL = ".leaflet-tooltip.site-code-label"


def _label(page, sel: str, text: str, relative: bool):
    """Label tooltip center — viewport px (relative=False) for a real mouse
    click, or relative to the map container CENTER (relative=True) for
    pan/zoom-stability checks."""
    return page.evaluate("""([sel, text, relative]) => {
        const t = [...document.querySelectorAll(sel)]
            .find(x => x.textContent.includes(text));
        const c = document.querySelector('.dcim-map-wrap .leaflet-container');
        if (!t || !c) return null;
        const r = t.getBoundingClientRect();
        const cr = c.getBoundingClientRect();
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        if (!relative) return {x, y};
        return {x: x - (cr.left + cr.width / 2), y: y - (cr.top + cr.height / 2)};
    }""", [sel, text, relative])


def _click_label(page, sel: str, text: str, label: str) -> None:
    """Real mouse click on the label pill. The map SEARCH BOX overlays the
    top of the map and can cover a pill (the click would land in its
    input, not on the map) — so scan points across the pill and pick one
    whose elementFromPoint reaches the leaflet container."""
    pt = page.evaluate("""([sel, text]) => {
        const t = [...document.querySelectorAll(sel)]
            .find(x => x.textContent.includes(text));
        if (!t) return null;
        const r = t.getBoundingClientRect();
        for (let x = r.left + 4; x <= r.right - 4; x += 5) {
            for (const y of [r.top + r.height / 2, r.top + 3, r.bottom - 3]) {
                const e = document.elementFromPoint(x, y);
                if (e && e.closest('.leaflet-container')) return {x, y};
            }
        }
        return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    }""", [sel, text])
    check(label, pt is not None, True)
    if pt:
        page.mouse.click(pt["x"], pt["y"])  # tooltip is pointer-events:none


def _shift(a: dict, b: dict) -> float:
    if not a or not b:
        return 999.0
    return max(abs(a["x"] - b["x"]), abs(a["y"] - b["y"]))


def test(page, errors) -> None:
    tok = login_token()
    s1 = api("POST", "/dcim/sites", tok=tok, payload={"name": "zz-live-s1"})
    ra = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": s1["id"], "name": "zz-liveA", "kind": "room",
        "latitude": LAT, "longitude": LON,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    rb = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": s1["id"], "name": "zz-liveB", "kind": "room",
        "latitude": LAT + 0.004, "longitude": LON + 0.004,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    try:
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(1.5)

        # Site selected -> map live at its zone view.
        check("site1 tree row clicked",
              click_tree_row(page, "zz-live-s1", wait=15.0), True)
        page.wait_for_function(FILL_JS, timeout=15000)
        time.sleep(3.0)

        # Select room A from the tree (-> PLAN by pref), then toggle Carte:
        # this persists dcim-mode-room='map' in the live session, so the
        # NEXT room selection stays on the map (live path).
        check("room zz-liveA tree row clicked",
              click_tree_row(page, "zz-liveA", wait=15.0), True)
        page.locator(".plan-space .q-btn-toggle button",
                     has_text="Carte").click()
        page.wait_for_function(
            """() => !!document.querySelector(
                '.leaflet-overlay-pane path[stroke="#ef4444"]')""",
            timeout=15000)
        time.sleep(2.5)
        lid = page.evaluate(LID_JS)
        check("one live map container after Carte toggle",
              lid["n"] == 1 and lid["id"] is not None, True)
        base_id = lid["id"]
        pA0 = _label(page, ROOM_LABEL, "zz-liveA", relative=True)
        pB0 = _label(page, ROOM_LABEL, "zz-liveB", relative=True)
        check("room labels A and B found on the live map",
              pA0 is not None and pB0 is not None, True)

        # CLICK room B's LABEL on the map -> selects B, mode stays 'map'
        # (pref now 'map') -> LIVE path: no leaflet rebuild, no fly (visible).
        _click_label(page, ROOM_LABEL, "zz-liveB",
                     "room B label found for the click")
        time.sleep(2.5)
        lid = page.evaluate(LID_JS)
        check("click on room B label -> Leaflet element NOT rebuilt "
              "(same _leaflet_id, one container)",
              lid["n"] == 1 and lid["id"] == base_id, True)
        check("room B selected -> one selection halo", page.evaluate(HALO_JS), 1)
        pB1 = _label(page, ROOM_LABEL, "zz-liveB", relative=True)
        pA1 = _label(page, ROOM_LABEL, "zz-liveA", relative=True)
        check(f"no pan/zoom on the B click (label shift "
              f"{_shift(pA0, pA1):.1f}/{_shift(pB0, pB1):.1f}px, expected <= 4)",
              _shift(pA0, pA1) <= 4.0 and _shift(pB0, pB1) <= 4.0, True)

        # CLICK the SITE label -> site selected (zone filled), halo gone,
        # toggle hides — still the SAME leaflet element. The search box
        # overlays the top of the map and may cover the pill: pan the map
        # down a little first (a pan does NOT rebuild the leaflet element).
        mc = page.evaluate("""() => {
            const r = document.querySelector('.leaflet-container')
                .getBoundingClientRect();
            return {x: r.left + r.width / 2, y: r.top + r.height / 2};
        }""")
        page.mouse.move(mc["x"], mc["y"])
        page.mouse.down()
        page.mouse.move(mc["x"], mc["y"] + 100, steps=10)
        page.mouse.up()
        time.sleep(2.0)
        _click_label(page, SITE_LABEL, "zz-live-s1",
                     "site1 label found for the click")
        page.wait_for_function(FILL_JS, timeout=15000)
        time.sleep(2.0)
        lid = page.evaluate(LID_JS)
        check("click on site label -> Leaflet element NOT rebuilt",
              lid["n"] == 1 and lid["id"] == base_id, True)
        check("site selected via label -> zone filled violet",
              page.evaluate(FILL_JS), True)
        check("site selected -> room halo gone", page.evaluate(HALO_JS), 0)
        check("site selected -> Carte/Plan toggle hidden",
              page.evaluate(
                  "() => document.querySelectorAll("
                  "'.plan-space .q-btn-toggle').length"), 0)

        # CLICK empty ground (bottom-left of the map, away from pins) ->
        # deselect, STILL no rebuild.
        mr = page.evaluate("""() => {
            const r = document.querySelector('.leaflet-container')
                .getBoundingClientRect();
            return {x: r.left + 15, y: r.top + r.height - 15};
        }""")
        page.mouse.click(mr["x"], mr["y"])
        time.sleep(2.5)
        lid = page.evaluate(LID_JS)
        check("empty-ground click -> Leaflet element NOT rebuilt",
              lid["n"] == 1 and lid["id"] == base_id, True)
        check("deselected -> no halo", page.evaluate(HALO_JS), 0)
        check("deselected -> no filled zone", page.evaluate(FILL_JS), False)
        check("no JS page errors", errors == [])
    finally:
        for r in (ra, rb):
            cleanup_delete(f"/dcim/rooms/{r['id']}", tok)
        cleanup_delete(f"/dcim/sites/{s1['id']}", tok)


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
