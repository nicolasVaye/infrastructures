"""Map label pile-up regression: the site name label must never overlap
room pins or room name labels, at the flyTo zoom AND after wheel zoom
in/out AND fully zoomed out.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_map_label_clash.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import check, nav, run, shot# noqa: E402

CLASH_JS = """() => {
    const rect = (el) => { const r = el.getBoundingClientRect();
        return {x: r.x, y: r.y, w: r.width, h: r.height}; };
    const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w
                          && a.y < b.y + b.h && b.y < a.y + a.h;
    const sites = [...document.querySelectorAll(
        '.leaflet-tooltip.site-code-label')].map(rect);
    const others = [
        ...document.querySelectorAll('.leaflet-tooltip.room-name-label'),
        ...document.querySelectorAll(
            '.leaflet-marker-icon:not(.site-label-anchor)'),
    ].map(rect).filter(r => r.w > 0 && r.h > 0);
    const clashes = [];
    for (const s of sites)
        for (const o of others)
            if (overlap(s, o)) clashes.push({site: s, other: o});
    return {n_site_labels: sites.length, n_others: others.length,
            clashes};
}"""


ZONE_JS = """() => {
    const mapR = document.querySelector('.leaflet-container')
        .getBoundingClientRect();
    const visible = (r) => r.width > 0 && r.x < mapR.x + mapR.width
        && r.x + r.width > mapR.x && r.y < mapR.y + mapR.height
        && r.y + r.height > mapR.y;
    // dashed zone circles render as SVG paths in the overlay pane;
    // Leaflet culls off-screen circles to an empty path ("M0 0", w=0)
    const circles = [...document.querySelectorAll(
        '.leaflet-overlay-pane svg path[stroke-dasharray="6 6"]')]
        .map(p => p.getBoundingClientRect())
        .filter(r => r.width > 100);  // visible = not culled, px-based
    const labels = [...document.querySelectorAll(
        '.leaflet-tooltip.site-code-label')]
        .map(el => el.getBoundingClientRect())
        .filter(visible);  // off-screen labels cannot pile up visually
    const outside = labels.filter(l => !circles.some(c =>
        l.x >= c.x - 1 && l.x + l.width <= c.x + c.width + 1 &&
        l.y >= c.y - 1 && l.y + l.height <= c.y + c.height + 1));
    return {n_circles: circles.length,
            max_w: circles.reduce((m, c) => Math.max(m, c.width), 0),
            n_labels: labels.length, labels_outside: outside.length};
}"""


def probe_zoom(page, label: str) -> None:
    time.sleep(1.5)
    res = page.evaluate(CLASH_JS)
    check(f"{label}: site labels drawn", res["n_site_labels"] >= 1)
    if res["clashes"]:
        print(f"  clashes at {label}:", res["clashes"][:4])
    check(f"{label}: no label/pin clash", res["clashes"], [])
    z = page.evaluate(ZONE_JS)
    print(f"  {label}: {z['n_circles']} zone circle(s), max_w="
          f"{z['max_w']:.0f}px, {z['n_labels']} label(s), "
          f"{z['labels_outside']} outside")
    check(f"{label}: zone circle visible (>100px)", z["max_w"] > 100)
    check(f"{label}: every site label inside its zone circle",
          z["labels_outside"], 0)


def test(page) -> None:
    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".leaflet-container", timeout=15000)

    # Select the site in the left tree -> map flies to its zone.
    page.evaluate("""() => {
        const rows = [...document.querySelectorAll(
            '.racks-tree-box tbody tr')];
        const tr = rows.find(r => r.textContent.includes('DC Lyon Est'));
        if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(5.0)  # flyTo + cluster/label layers redraw
    probe_zoom(page, "flyTo zoom")

    box = page.locator(".leaflet-container").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    # Zoom IN twice (wheel over the map center).
    for i in range(2):
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, -240)
        time.sleep(2.5)
    probe_zoom(page, "zoomed in x2")

    # Zoom back OUT four steps (past the flyTo zoom, to ~z6).
    for i in range(4):
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, 240)
        time.sleep(2.5)
    probe_zoom(page, "zoomed out x4")

    # Screenshot the map area for the record.
    shot(page.locator(".leaflet-container"), "map_label_offset.png")  # portable dir


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
