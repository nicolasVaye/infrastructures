"""Zoom stability when toggling site <-> its own room on /dcim/sites.

Selecting a SITE flew to _zone_view (largest zoom <= 18 where the whole
zone fits in ~170 px — often 18 for a single-room site); selecting a
ROOM flew to _solo_zoom(base=15) — the zoom ping-ponged 18 -> 15 -> 18
("DC Lyon Est" + "Salle A1"). Now switching between a site and one of
its OWN rooms keeps the current zoom when it still fits.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_select_zoom_stable.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, login_token, nav, run  # noqa: E402

HOOK_JS = """() => {
    window.__mv = {n: 0, c: null, z: null};
    const of = L.Map.prototype.fire;
    L.Map.prototype.fire = function (type, ...a) {
        if (type === 'moveend') {
            window.__mv.n++;
            const c = this.getCenter();
            window.__mv.c = [c.lat, c.lng];
            window.__mv.z = this.getZoom();
        }
        return of.call(this, type, ...a);
    };
}"""

CLICK_JS = """(name) => {
    const rows = [...document.querySelectorAll('.dcim-sites-tree tbody tr')];
    const tr = rows.find(r => r.textContent.includes(name));
    if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    return !!tr;
}"""

MV_JS = "() => window.__mv"


def settle(page, n_prev, timeout=8000):
    """Wait for the next moveend, then read the view. A flyTo to an
    IDENTICAL view fires no moveend — that is fine, the zoom is what we
    assert and it just did not change."""
    try:
        page.wait_for_function(
            f"() => window.__mv && window.__mv.n > {n_prev}", timeout=timeout)
    except Exception:
        pass
    time.sleep(1.0)
    return page.evaluate(MV_JS)


def test(page, errors) -> None:
    tok = login_token()
    room = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                if r["name"] == "Salle A1")
    site = next(s for s in api("GET", "/dcim/sites", tok=tok)
                if s["id"] == room["site_id"])
    print("site:", site["name"], "| room:", room["name"])

    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".dcim-sites-tree", timeout=15000)
    page.wait_for_selector(".leaflet-container", timeout=15000)
    page.evaluate(HOOK_JS)
    time.sleep(1.5)
    base = page.evaluate(MV_JS)
    print("initial view:", base)

    # 1. select the SITE -> zone-view zoom
    check("site row clicked", page.evaluate(CLICK_JS, site["name"]))
    mv1 = settle(page, base["n"])
    z1 = mv1["z"]
    print("after site select:", mv1)
    check("site selection flew the map", mv1["n"] > base["n"] and z1)

    # 2. select its ROOM -> the zoom must STAY at the site's zoom
    check("room row clicked", page.evaluate(CLICK_JS, "Salle A1"))
    mv2 = settle(page, mv1["n"])
    print("after room select:", mv2)
    check("room of the selected site KEEPS the zoom (no zoom-out)",
          mv2["z"], z1)

    # 3. re-select the SITE -> the zoom must STAY as well
    check("site row clicked again", page.evaluate(CLICK_JS, site["name"]))
    mv3 = settle(page, mv2["n"])
    print("after site re-select:", mv3)
    check("re-selecting the site KEEPS the zoom (no ping-pong)",
          mv3["z"], z1)

    # 4. a FRESH room (another site): the middle pane switches to THAT
    #    room's 2D plan (v8 merge — a room click no longer flies the
    #    hidden map, it shows the plan); going back to its site restores
    #    the map with a flown zoom.
    page.evaluate(CLICK_JS, site["name"])  # toggle -> deselect -> map
    time.sleep(1.5)
    check("deselect returns to MAP mode",
          page.evaluate(
              "() => !!document.querySelector('.leaflet-container')"), True)
    mv4 = page.evaluate(MV_JS)
    other = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r["id"] != room["id"]
                 and r.get("width_m") and r.get("length_m"))
    check("fresh room row clicked", page.evaluate(CLICK_JS, other["name"]))
    time.sleep(2.0)
    # the plan header card (room name — dims) is a SIBLING of the
    # canvas wrap, both inside the outer .plan-space container
    plan_txt = page.evaluate(
        "() => { const w = document.querySelector('.plan-space');"
        " return w ? w.innerText : ''; }")
    check("fresh room switches the middle pane to ITS plan",
          other["name"] in plan_txt, True)
    osite = next(s for s in api("GET", "/dcim/sites", tok=tok)
                 if s["id"] == other["site_id"])
    page.evaluate(CLICK_JS, osite["name"])
    mv5 = settle(page, mv4["n"])
    print("site of fresh room:", mv5)
    check("back to MAP mode with a flown zoom for that site",
          page.evaluate(
              "() => !!document.querySelector('.leaflet-container')")
          and mv5["z"] is not None, True)

    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
