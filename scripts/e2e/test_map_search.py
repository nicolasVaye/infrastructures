"""Map search (Nominatim) regression: a valid query must drop the rose
result marker + fly the map; a bogus query must show the localized
'no result' toast; a second search must REPLACE the marker (exactly one
rose circle), thanks to the robust _remove_layer.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_map_search.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import check, nav, run  # noqa: E402

ROSE = "e11d48"  # #e11d48 search-result circleMarker stroke

STATE_JS = """() => ({
    rose: [...document.querySelectorAll('.leaflet-overlay-pane svg path')]
        .filter(p => (p.getAttribute('stroke') || '').toLowerCase()
            .includes('%s')).length,
    toasts: [...document.querySelectorAll('.toast .toast-message')]
        .map(t => t.textContent.trim()),
})""" % ROSE


SUGG_JS = """() => {
    const wrap = document.querySelector("input[placeholder*='Rechercher']")
        .closest('div[style*="position: absolute"]');
    const box = wrap && wrap.lastElementChild;  // suggestions dropdown
    const visible = box && getComputedStyle(box).display !== 'none';
    const items = box ? [...box.querySelectorAll('button')]
        .map(b => (b.querySelector('.sugg-label') || b).textContent.trim())
        : [];
    return {visible: !!visible, items};
}"""

# per-item label + data-dist (meters to the map center, set server-side
# when the suggestions are ranked by proximity)
SUGG_DIST_JS = """() => {
    const wrap = document.querySelector("input[placeholder*='Rechercher']")
        .closest('div[style*="position: absolute"]');
    const box = wrap && wrap.lastElementChild;
    const visible = box && getComputedStyle(box).display !== 'none';
    const items = box ? [...box.querySelectorAll('button')].map(b => ({
        label: (b.querySelector('.sugg-label') || b).textContent.trim(),
        dist: b.getAttribute('data-dist')
            ? parseInt(b.getAttribute('data-dist'), 10) : null,
    })) : [];
    return {visible: !!visible, items};
}"""

# per-item rendering: icon ligature, computed justify-content of the
# q-btn content, and the label's text-align / text-overflow
SUGG_ITEM_JS = """() => {
    const wrap = document.querySelector("input[placeholder*='Rechercher']")
        .closest('div[style*="position: absolute"]');
    const box = wrap && wrap.lastElementChild;
    return box ? [...box.querySelectorAll('button')].map(b => {
        const icon = b.querySelector('.q-icon');
        const content = b.querySelector('.q-btn__content');
        const label = b.querySelector('.sugg-label');
        return {
            icon: icon ? icon.textContent.trim() : null,
            justify: content ? getComputedStyle(content).justifyContent : null,
            align: label ? getComputedStyle(label).textAlign : null,
            overflow: label ? getComputedStyle(label).textOverflow : null,
        };
    }) : [];
}"""


def search(page, q: str) -> None:
    t = page.locator("input[placeholder*='Rechercher']").first
    t.click()
    t.fill(q)
    page.keyboard.press("Enter")


def wait_sugg_open(page, timeout=12000) -> None:
    page.wait_for_function(
        "() => { const w = document.querySelector("
        "\"input[placeholder*='Rechercher']\")"
        ".closest('div[style*=\"position: absolute\"]').lastElementChild;"
        " return w && getComputedStyle(w).display !== 'none'"
        " && w.querySelectorAll('button').length > 0; }",
        timeout=timeout)


def wait_sugg_hidden(page, timeout=5000) -> None:
    page.wait_for_function(
        "() => { const w = document.querySelector("
        "\"input[placeholder*='Rechercher']\")"
        ".closest('div[style*=\"position: absolute\"]').lastElementChild;"
        " return !w || getComputedStyle(w).display === 'none'; }",
        timeout=timeout)


def test(page, errors) -> None:
    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".leaflet-container", timeout=15000)
    check("search input present",
          page.locator("input[placeholder*='Rechercher']").count() == 1)

    # --- autocomplete: type 'Lyo', suggestions appear while typing ---
    t = page.locator("input[placeholder*='Rechercher']").first
    t.click()
    page.keyboard.type("Lyon", delay=80)
    page.wait_for_function(
        "() => { const w = document.querySelector("
        "\"input[placeholder*='Rechercher']\")"
        ".closest('div[style*=\"position: absolute\"]').lastElementChild;"
        " return w && getComputedStyle(w).display !== 'none'"
        " && w.querySelectorAll('button').length > 0; }",
        timeout=12000)
    sugg = page.evaluate(SUGG_JS)
    print("suggestions for 'Lyon':", sugg)
    check("autocomplete: dropdown visible with suggestions",
          sugg["visible"] and len(sugg["items"]) >= 1)
    check("autocomplete: a suggestion mentions Lyon",
          any("Lyon" in i for i in sugg["items"]))
    check("autocomplete: labels unique",
          len(sugg["items"]) == len({i.casefold() for i in sugg["items"]}))
    check("autocomplete: best match first (Lyon city first)",
          sugg["items"][0].startswith("Lyon,"))

    # --- rendering: icon per item + LEFT-aligned single-line label ---
    items = page.evaluate(SUGG_ITEM_JS)
    print("rendered items:", items)
    check("autocomplete: every suggestion has an icon",
          len(items) >= 1 and all(i["icon"] for i in items))
    check("autocomplete: city result icon is location_city",
          items and items[0]["icon"] == "location_city")
    check("autocomplete: content left-aligned (justify-content flex-start)",
          all(i["justify"] in ("flex-start", "flow-start", "start")
              for i in items))
    check("autocomplete: label left-aligned with ellipsis",
          all(i["align"] == "left" and i["overflow"] == "ellipsis"
              for i in items))

    # click the first suggestion -> fly + rose marker + dropdown closed
    page.evaluate("""() => {
        const w = document.querySelector("input[placeholder*='Rechercher']")
            .closest('div[style*="position: absolute"]').lastElementChild;
        w.querySelector('button').dispatchEvent(
            new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(8.0)
    s = page.evaluate(STATE_JS)
    sugg_after = page.evaluate(SUGG_JS)
    print("after pick:", s, sugg_after)
    check("suggestion click: rose result marker", s["rose"] == 1)
    check("suggestion click: dropdown closed", sugg_after["visible"] is False)

    # --- dismiss: Escape or a click outside the search box closes it ---
    t.fill('')
    page.keyboard.type("Lyon", delay=80)
    wait_sugg_open(page)
    page.keyboard.press("Escape")
    wait_sugg_hidden(page)
    check("dismiss: Escape closes the dropdown",
          page.evaluate(SUGG_JS)["visible"] is False)

    t.fill('')
    page.keyboard.type("Lyon", delay=80)
    wait_sugg_open(page)
    # click the CENTER of the Leaflet container (the old fixed 500,500
    # now lands inside the 340px tree card: a room row there would switch
    # the middle pane to PLAN mode and unmount the map/search box)
    mbox = page.locator(".leaflet-container").bounding_box()
    # bottom-LEFT of the map: the open dropdown (sugg-box, top-right)
    # covers the center, and the zoom control sits top-left
    page.mouse.click(mbox["x"] + 60, mbox["y"] + mbox["height"] - 60)
    wait_sugg_hidden(page)
    check("dismiss: click outside the search box closes the dropdown",
          page.evaluate(SUGG_JS)["visible"] is False)

    # --- regression: Escape then COMPLETING the query must reopen ---
    # (a JS-side hide desynced NiceGUI's style dict: the next
    #  'display: flex' was deduped and never pushed -> stuck closed)
    t.fill('marchep')
    wait_sugg_open(page)
    sugg_m = page.evaluate(SUGG_JS)
    check("reopen: 'marchep' shows suggestions",
          any("Marcheprime" in i for i in sugg_m["items"]))
    page.keyboard.press("Escape")
    wait_sugg_hidden(page)
    check("reopen: Escape closes the 'marchep' dropdown",
          page.evaluate(SUGG_JS)["visible"] is False)
    t.click()                       # back into the field (no clear)
    page.keyboard.type("rim", delay=80)   # -> "marcheprim"
    wait_sugg_open(page)            # must REOPEN with fresh results
    sugg_m2 = page.evaluate(SUGG_JS)
    print("suggestions for 'marcheprim' after Escape:", sugg_m2)
    check("reopen: completing the query after Escape reopens the dropdown",
          sugg_m2["visible"] and len(sugg_m2["items"]) >= 1)
    check("reopen: 'marcheprim' still suggests Marcheprime",
          any("Marcheprime" in i for i in sugg_m2["items"]))

    # --- proximity: suggestions ranked by distance to the map center ---
    # Track the REAL map center through Leaflet's moveend so we wait for
    # the flyTo to settle (state['map_view'] is only updated on moveend).
    page.evaluate("""() => {
        window.__mv = {n: 0, c: null};
        const of = L.Map.prototype.fire;
        L.Map.prototype.fire = function (type, ...a) {
            if (type === 'moveend') {
                window.__mv.n++;
                const c = this.getCenter();
                window.__mv.c = [c.lat, c.lng];
            }
            return of.call(this, type, ...a);
        };
    }""")
    search(page, "Bordeaux")  # fly the map to Bordeaux first
    page.wait_for_function(
        "() => [...document.querySelectorAll('.leaflet-overlay-pane svg path')]"
        ".filter(p => (p.getAttribute('stroke') || '').toLowerCase()"
        ".includes('%s')).length === 1" % ROSE, timeout=12000)
    page.wait_for_function(
        "() => window.__mv.c && Math.abs(window.__mv.c[0] - 44.84) < 0.5"
        " && Math.abs(window.__mv.c[1] + 0.58) < 0.5", timeout=15000)
    print("map center after flyTo:", page.evaluate("() => window.__mv.c"))
    t = page.locator("input[placeholder*='Rechercher']").first
    t.click()
    t.fill('')
    page.keyboard.type("saint andré", delay=60)
    page.wait_for_function(
        "() => { const w = document.querySelector("
        "\"input[placeholder*='Rechercher']\")"
        ".closest('div[style*=\"position: absolute\"]').lastElementChild;"
        " return w && getComputedStyle(w).display !== 'none'"
        " && w.querySelectorAll('button').length > 0; }",
        timeout=12000)
    near = page.evaluate(SUGG_DIST_JS)
    print("suggestions for 'saint andré' near Bordeaux:", near)
    check("proximity: dropdown visible with several suggestions",
          near["visible"] and len(near["items"]) >= 2)
    check("proximity: every item carries data-dist (meters to center)",
          all(i["dist"] is not None for i in near["items"]))
    check("proximity: nearest first (Saint-André-de-Cubzac, near Bordeaux)",
          "Cubzac" in near["items"][0]["label"])
    dists = [i["dist"] for i in near["items"]]
    check("proximity: first result closer to the center than the last",
          dists[0] < dists[-1])

    # --- BAN: a French house-number query resolves to the EXACT building
    # (api-adresse.data.gouv.fr), not to a street centroid ---
    t3 = page.locator("input[placeholder*='Rechercher']").first
    t3.click()
    t3.fill("")
    page.keyboard.type("12 rue de france 69100", delay=60)
    page.wait_for_function(
        "() => { const w = document.querySelector("
        "\"input[placeholder*='Rechercher']\")"
        ".closest('div[style*=\"position: absolute\"]').lastElementChild;"
        " return w && getComputedStyle(w).display !== 'none'"
        " && w.querySelectorAll('button').length > 0; }",
        timeout=12000)
    sugg_ban = page.evaluate(SUGG_JS)
    print("suggestions for '12 rue de france 69100':", sugg_ban)
    check("BAN autocomplete: exact house '12 ... Rue de France' leads",
          len(sugg_ban["items"]) >= 1
          and sugg_ban["items"][0].startswith("12")
          and "Rue de France" in sugg_ban["items"][0])
    search(page, "12 rue de France, 69100 Villeurbanne")
    page.wait_for_function(
        "() => [...document.querySelectorAll('.leaflet-overlay-pane svg path')]"
        ".filter(p => (p.getAttribute('stroke') || '').toLowerCase()"
        ".includes('%s')).length === 1" % ROSE, timeout=12000)
    page.wait_for_function(
        "() => window.__mv.c && Math.abs(window.__mv.c[0] - 45.766997) < 0.01"
        " && Math.abs(window.__mv.c[1] - 4.887195) < 0.01", timeout=15000)
    c = page.evaluate("() => window.__mv.c")
    print("map center after BAN house search:", c)
    check("BAN search: map flew to the exact house (45.766997, 4.887195)",
          c is not None and abs(c[0] - 45.766997) < 0.01
          and abs(c[1] - 4.887195) < 0.01)

    # --- partial word: 'marchep' must suggest Marcheprime (prefix
    # matching — Nominatim /search alone returns nothing here) ---
    t2 = page.locator("input[placeholder*='Rechercher']").first
    t2.click()
    t2.fill("")
    page.keyboard.type("marchep", delay=80)
    page.wait_for_function(
        "() => { const w = document.querySelector(\"input[placeholder*='Rechercher']\")"
        ".closest('div[style*=\"position: absolute\"]').lastElementChild;"
        " return w && getComputedStyle(w).display !== 'none'"
        " && w.querySelectorAll('button').length > 0; }",
        timeout=12000)
    sugg2 = page.evaluate(SUGG_JS)
    print("suggestions for 'marchep':", sugg2)
    check("autocomplete prefix: 'marchep' suggests Marcheprime",
          any("Marcheprime" in i for i in sugg2["items"]))
    check("autocomplete prefix: labels unique",
          len(sugg2["items"]) == len({i.casefold() for i in sugg2["items"]}))
    # Enter on the partial word must also find it (suggest-first path)
    page.keyboard.press("Enter")
    time.sleep(8.0)
    s = page.evaluate(STATE_JS)
    print("enter on 'marchep':", s)
    check("enter on partial word: rose result marker", s["rose"] == 1)

    # --- Enter path still works ---
    search(page, "Lyon")
    time.sleep(8.0)
    s = page.evaluate(STATE_JS)
    print("lyon:", s)
    check("valid query: rose result marker", s["rose"] == 1)
    check("valid query: no error toast", s["toasts"] == [])

    search(page, "zzzzqqqqxyz")
    # bogus query: Photon (5 s leash) + Nominatim in parallel, then the hit
    # fallback — the toast can take ~6 s to appear, and only lives 4 s:
    # wait for it to APPEAR instead of sleeping a fixed time
    try:
        page.wait_for_function(
            "() => [...document.querySelectorAll('.toast .toast-message')]"
            ".some(t => /Aucun|result/i.test(t.textContent))",
            timeout=15000)
        toast_seen = True
    except Exception:
        toast_seen = False
    s = page.evaluate(STATE_JS)
    print("bogus:", s)
    check("bogus query: localized no-result toast", toast_seen)

    search(page, "Marseille")
    time.sleep(8.0)
    s = page.evaluate(STATE_JS)
    print("marseille:", s)
    check("second search replaces the marker (exactly one rose)",
          s["rose"] == 1)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
