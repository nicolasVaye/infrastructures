"""Regression: zooming + selecting sites must not leak map layers.

NiceGUI's Leaflet.remove_layer() raised ValueError (list.remove first)
before sending the JS removal, so orphaned markers/permanent tooltips
accumulated on every zoom redraw — after enough zooms the page froze
('map locked, dashed circle gone'). Also: at the flyTo target zoom the
px-based zone circle must be visible and the map must stay draggable.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_map_layer_leak.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import check, nav, run, shot# noqa: E402

STATE_JS = """() => {
    const pane = document.querySelector('.leaflet-map-pane');
    const circles = [...document.querySelectorAll(
        '.leaflet-overlay-pane svg path[stroke-dasharray="6 6"]')]
        .map(p => Math.round(p.getBoundingClientRect().width))
        .filter(w => w > 100);  // visible (non-culled) zone circles
    const labels = [...document.querySelectorAll(
        '.leaflet-tooltip.site-code-label')].map(l => l.textContent.trim());
    const roomLabels = [...document.querySelectorAll(
        '.leaflet-tooltip.room-name-label')].map(l => l.textContent.trim());
    const pins = document.querySelectorAll(
        '.leaflet-marker-icon:not(.site-label-anchor)').length;
    return {transform: pane ? pane.style.transform : null,
            circles, labels, roomLabels, pins};
}"""


def wait_map_idle(page, timeout: float = 30.0) -> None:
    """Wait until the map is at rest: no zoom animation class AND the
    moveend counter stable for 1.5 s (flyTo blocks interaction during its
    animation and the overlay pane is scale-transformed mid-flight —
    measuring circle widths then gives absurd values)."""
    page.wait_for_function(
        "() => !document.querySelector('.leaflet-container')"
        " || !document.querySelector('.leaflet-container')"
        ".classList.contains('leaflet-zoom-anim')",
        timeout=timeout * 1000)
    deadline = time.time() + timeout
    last = -1
    while time.time() < deadline:
        c = page.evaluate("() => window.__moveCount || 0")
        if c == last:
            time.sleep(1.5)
            if page.evaluate("() => window.__moveCount || 0") == last:
                return
        last = c
        time.sleep(0.4)


def click_tree(page, text: str) -> None:
    page.evaluate("""(text) => {
        const rows = [...document.querySelectorAll('.racks-tree-box tbody tr')];
        const tr = rows.find(r => r.textContent.includes(text));
        if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""", text)


def test(page, errors) -> None:
    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".leaflet-container", timeout=15000)
    page.evaluate("""() => {
        window.__moveCount = 0;
        const of = L.Map.prototype.fire;
        L.Map.prototype.fire = function(type, ...rest) {
            if (type === 'moveend') window.__moveCount++;
            return of.call(this, type, ...rest);
        };
    }""")
    box = page.locator(".leaflet-container").bounding_box()
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2

    # start at a LOW zoom (the reported scenario)
    for _ in range(6):
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, 240)
        time.sleep(1.2)
    wait_map_idle(page)
    s = page.evaluate(STATE_JS)
    print("low zoom:", s)
    check("low zoom: zone circles visible", len(s["circles"]) >= 1)

    # select a site in the tree -> flyTo
    click_tree(page, "DC Lyon Est")
    time.sleep(3.0)
    wait_map_idle(page)
    s = page.evaluate(STATE_JS)
    print("after flyTo:", s)
    check("after flyTo: DC Lyon Est label present once",
          s["labels"].count("DC Lyon Est") == 1)
    check("after flyTo: zone circle visible", len(s["circles"]) >= 1)

    # stress: alternate zooms + site selections
    for i in range(4):
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, -240 if i % 2 == 0 else 240)
        time.sleep(1.5)
        click_tree(page, "NAICCA" if i % 2 == 0 else "DC Lyon Est")
        time.sleep(2.0)
        wait_map_idle(page)
    wait_map_idle(page)
    s = page.evaluate(STATE_JS)
    print("after stress:", s)
    check("no duplicated site labels after stress",
          all(s["labels"].count(x) == 1 for x in set(s["labels"])))
    # A site click now really FLIES the map to the site's zone (zoom ~13+),
    # so every room of that site is visible unclustered — the leak
    # invariant is UNIQUENESS of the labels, not their count.
    check("no duplicated room labels after stress",
          len(s["roomLabels"]) == len(set(s["roomLabels"])), True)
    check("zone circle still visible after stress", len(s["circles"]) >= 1)
    print("circle widths after stress:", s["circles"])
    # At rest (wait_map_idle) a meters-based zone circle can legitimately
    # be several hundred px at zone zoom — the regression to catch is the
    # mid-flight scale monster (tens of thousands of px), not the size.
    check("zone circles stay px-sized during/after flyTo",
          all(0 < w < 4000 for w in s["circles"]))

    # the map must still be draggable
    before = s["transform"]
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 120, cy + 60, steps=8)
    page.mouse.up()
    time.sleep(2.0)
    after = page.evaluate(
        "() => document.querySelector('.leaflet-map-pane').style.transform")
    print("drag:", before, "->", after)
    check("map still draggable after zoom/select stress", before != after)
    check("no JS page errors", errors == [])

    shot(page.locator(".leaflet-container"), "map_no_leak.png")  # portable dir


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
