"""Map selection visuals + label clicks (v7.65):

- NO dashed identity ring around room/datacenter pins anymore (visual
  clutter) — the kind color stays on the pin icon + label only;
- the selection halo of a room/datacenter is ONE solid soft-red ring
  (#ef4444 = SELECTION_COLOR), no amber/blue kind distinction, and it is
  distinct from the rose search pin (#e11d48) so selectors never collide;
- a SELECTED site has no pin/halo: its dashed violet zone circle is
  FILLED with semi-transparent violet (fill-opacity 0.18); unselected
  sites keep the faint 0.03 fill;
- CLICKING A LABEL behaves like clicking the icon: a room's name label
  selects (or Ctrl-moves) the room — the per-room hit radius covers the
  label; a site's label pill selects the site, re-click deselects it
  (same as its tree row). Label tooltips are pointer-events:none, so a
  real mouse click at the pill's coordinates reaches the map.

Fixtures are zz-* created via the API at a spot far from the real
dataset (a room needs explicit lat/lon to sit on the map).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_map_selection_style.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, cleanup_delete, click_tree_row, login_token, nav, run  # noqa: E402

LAT, LON = 46.7, 2.4  # rural France, far from any real site

HALO_JS = """() => [...document.querySelectorAll(
    '.leaflet-overlay-pane path[stroke="#ef4444"]:not([stroke-dasharray])')].length"""
RINGS_JS = """() => [...document.querySelectorAll(
    '.leaflet-overlay-pane path[stroke-dasharray="4 4"]')].length"""
ZONES_JS = """() => [...document.querySelectorAll(
    '.leaflet-overlay-pane path[stroke="#8b5cf6"]')]
    .map(p => p.getAttribute('fill-opacity'))"""


def _label_center(page, sel: str, text: str):
    """Viewport center of a map label tooltip containing ``text``."""
    return page.evaluate("""([sel, text]) => {
        const t = [...document.querySelectorAll(sel)]
            .find(x => x.textContent.includes(text));
        if (!t) return null;
        const r = t.getBoundingClientRect();
        return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    }""", [sel, text])


def _click_label(page, sel: str, text: str, label: str) -> None:
    pt = _label_center(page, sel, text)
    check(label, pt is not None, True)
    if pt:
        # real mouse click at the pill center: the tooltip is
        # pointer-events:none, the click reaches the MAP underneath
        page.mouse.click(pt["x"], pt["y"])


def test(page, errors) -> None:
    tok = login_token()
    site = api("POST", "/dcim/sites", tok=tok, payload={"name": "zz-selsite"})
    room = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": site["id"], "name": "zz-selroom", "kind": "room",
        "latitude": LAT, "longitude": LON,
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    try:
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(1.5)
        check("zz room row clicked",
              click_tree_row(page, "zz-selroom", wait=15.0), True)
        time.sleep(2.5)
        # room click switches the middle pane to PLAN (room pref) — the
        # map is needed here, force it back with the Carte toggle
        page.locator(".plan-space .q-btn-toggle button",
                     has_text="Carte").click()
        page.wait_for_function(
            """() => !!document.querySelector(
                '.leaflet-overlay-pane path[stroke="#ef4444"]')""",
            timeout=15000)
        time.sleep(1.5)

        check("room selected -> ONE solid soft-red selection halo (#ef4444)",
              page.evaluate(HALO_JS), 1)
        check("no dashed identity rings around room pins anymore",
              page.evaluate(RINGS_JS), 0)
        fills = page.evaluate(ZONES_JS)
        check("site zones drawn (violet dashed)", len(fills) >= 1, True)
        check("room selected -> NO site zone filled (all faint 0.03)",
              all(f == "0.03" for f in fills), True)

        # empty ground (bottom-left map corner, away from pins/labels)
        # deselects
        mr = page.evaluate("""() => {
            const r = document.querySelector('.leaflet-container')
                .getBoundingClientRect();
            return {x: r.left + 15, y: r.top + r.height - 15};
        }""")
        page.mouse.click(mr["x"], mr["y"])
        time.sleep(2.5)
        check("empty ground click deselects (halo gone)",
              page.evaluate(HALO_JS), 0)

        # CLICK THE ROOM LABEL -> same as clicking the pin: room selected
        _click_label(page, ".leaflet-tooltip.room-name-label", "zz-selroom",
                     "zz room label found on the map")
        page.wait_for_function(
            """() => !!document.querySelector(
                '.leaflet-overlay-pane path[stroke="#ef4444"]')""",
            timeout=15000)
        time.sleep(1.0)
        check("click on the room LABEL selects the room (halo back)",
              page.evaluate(HALO_JS), 1)

        # CLICK THE SITE LABEL -> site selected (zone filled violet),
        # room halo gone
        _click_label(page, ".leaflet-tooltip.site-code-label", "zz-selsite",
                     "zz site label found on the map")
        page.wait_for_function(
            """() => [...document.querySelectorAll(
                '.leaflet-overlay-pane path[stroke="#8b5cf6"]')]
                .some(p => p.getAttribute('fill-opacity') === '0.18')""",
            timeout=15000)
        time.sleep(1.5)
        check("click on the SITE label selects the site (zone filled)",
              page.evaluate(ZONES_JS).count("0.18"), 1)
        check("site selected via label -> room halo gone",
              page.evaluate(HALO_JS), 0)

        # re-click the site label -> deselect (same as its tree row)
        _click_label(page, ".leaflet-tooltip.site-code-label", "zz-selsite",
                     "zz site label still found after fly")
        time.sleep(3.0)
        fills = page.evaluate(ZONES_JS)
        check("re-click on the site label deselects (no filled zone)",
              all(f == "0.03" for f in fills), True)
        check("no halo after label deselect", page.evaluate(HALO_JS), 0)

        # tree-row path still works: site row click -> filled zone
        check("zz site row clicked (tree)",
              click_tree_row(page, "zz-selsite", wait=15.0), True)
        page.wait_for_function(
            """() => [...document.querySelectorAll(
                '.leaflet-overlay-pane path[stroke="#8b5cf6"]')]
                .some(p => p.getAttribute('fill-opacity') === '0.18')""",
            timeout=15000)
        time.sleep(1.0)
        check("site selected via TREE row -> zone filled violet (0.18)",
              page.evaluate(ZONES_JS).count("0.18"), 1)
        check("no JS page errors", errors == [])
    finally:
        cleanup_delete(f"/dcim/rooms/{room['id']}", tok)
        cleanup_delete(f"/dcim/sites/{site['id']}", tok)


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
