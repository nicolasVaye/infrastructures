"""Merged /dcim/sites: the middle pane auto-switches Carte <-> Plan.

Since v8 the former /dcim/racks page lives INSIDE /dcim/sites
(proposition 1): selecting a ROOM in the tree switches the middle pane
to the room's 2D plan; selecting a SITE (or deselecting) switches back
to the Leaflet map. A segmented Carte/Plan toggle in the middle pane
header overrides the auto behavior manually. The right properties panel
adapts in plan mode: a selected rack gets the rack card. The legacy
/dcim/racks URL redirects to /dcim/sites.

Checks:
1. /dcim/sites starts in MAP mode (leaflet present, no plan canvas).
2. Clicking a room row -> PLAN mode (plan canvas present, leaflet gone),
   the toggle shows both Carte and Plan options.
3. Manual override: with a room selected, clicking "Carte" in the
   toggle shows the map again (room still selected); "Plan" switches
   back.
4. Clicking a rack row -> the properties panel carries the rack name.
5. Clicking the site row -> back to MAP mode, room deselected.
6. GET /dcim/racks redirects to /dcim/sites.
7. No JS page errors.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_sites_plan_mode.py
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import (BASE, api, check, click_tree_row, login_token, nav,
                  open_admin, run)


def _mode(page) -> dict:
    """Which mode the middle pane is in right now."""
    return page.evaluate("""() => ({
        leaflet: !!document.querySelector('.plan-space .leaflet-container'),
        plan: !!document.querySelector('.plan-space .room-plan-wrap'),
        toggle: !!document.querySelector('.plan-space .q-btn-toggle'),
    })""")


def _room_with_rack(tok):
    """A dimensioned room that also has at least one rack (dynamic —
    fixture names are NOT hardcoded, the dev DB evolves)."""
    racks = api("GET", "/dcim/racks", tok=tok)
    rooms = api("GET", "/dcim/rooms", tok=tok)
    rid = next((r["room_id"] for r in racks), None)
    room = next((r for r in rooms if r["id"] == rid
                 and r.get("width_m") and r.get("length_m")), None)
    if room is None:
        room = next((r for r in rooms
                     if r.get("width_m") and r.get("length_m")), None)
    assert room is not None, "no dimensioned room in the seed"
    rack = next((r for r in racks if r["room_id"] == room["id"]), None)
    return room, rack


def _room_flag_count(page) -> int:
    return page.evaluate(
        "() => document.querySelectorAll('tr:has(td .room-sel-flag)').length")


def test(page, errors) -> None:
    tok = login_token()
    room, rack = _room_with_rack(tok)

    nav(page, "/dcim/sites")
    m = _mode(page)
    check("starts in MAP mode (leaflet, no plan)", (m["leaflet"], m["plan"]),
          (True, False))
    check("Carte/Plan toggle HIDDEN with nothing selected",
          m["toggle"], False)

    # 2. room row click -> PLAN mode
    click_tree_row(page, room["name"])
    m = _mode(page)
    check("room click -> PLAN mode (plan, no leaflet)",
          (m["plan"], m["leaflet"]), (True, False))
    check("room row flagged selected", _room_flag_count(page) >= 1, True)
    check("plan pane rendered inside the middle pane", page.evaluate(
        "() => !!document.querySelector('.plan-space .room-plan-wrap')"),
        True)
    check("Carte/Plan toggle SHOWN with a room selected",
          page.evaluate(
              "() => !!document.querySelector('.plan-space .q-btn-toggle')"),
          True)
    addr = page.evaluate("""() => {
        const f = document.querySelector(
            '.props-panel .q-field.address-area textarea');
        return f ? f.value : null;
    }""")
    room_addr = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                     if r["id"] == room["id"]).get("address")
    check("plan-mode props panel carries the room address",
          addr, room_addr or "")

    # 3. manual override via the toggle (room stays selected)
    page.locator(".plan-space .q-btn-toggle button", has_text="Carte").click()
    time.sleep(1.5)
    m = _mode(page)
    check("toggle 'Carte' forces MAP while a room is selected",
          (m["leaflet"], m["plan"]), (True, False))
    check("room still selected in map mode", _room_flag_count(page) >= 1, True)
    page.locator(".plan-space .q-btn-toggle button", has_text="Plan").click()
    time.sleep(1.5)
    m = _mode(page)
    check("toggle 'Plan' forces PLAN mode", (m["plan"], m["leaflet"]),
          (True, False))

    # 4. rack row click -> the properties panel shows the rack card
    if rack is not None:
        click_tree_row(page, rack["name"])
        title = page.evaluate("""() => {
            const cards = [...document.querySelectorAll('.card.p-3')];
            const c = cards[cards.length - 1];
            return c.querySelector('.card-title').textContent;
        }""")
        check("props panel carries the clicked rack name", title,
              rack["name"])
    else:
        print("    [plan] no rack in the room — rack-card check skipped")

    # 5. site row click -> back to MAP mode, room deselected
    site = next(s for s in api("GET", "/dcim/sites", tok=tok)
                if s["id"] == room["site_id"])
    click_tree_row(page, site["name"])
    m = _mode(page)
    check("site click -> back to MAP mode", (m["leaflet"], m["plan"]),
          (True, False))
    check("room deselected after site click", _room_flag_count(page), 0)
    check("Carte/Plan toggle HIDDEN again (site only, no room)",
          page.evaluate(
              "() => !document.querySelector('.plan-space .q-btn-toggle')"),
          True)

    # 6. legacy URL redirects
    page.goto(f"{BASE}/dcim/racks", wait_until="networkidle")
    time.sleep(2.5)
    check("GET /dcim/racks redirects to /dcim/sites",
          page.url.rstrip("/").endswith("/dcim/sites"), True)
    check("redirected page renders the tree", page.evaluate(
        "() => !!document.querySelector('.racks-tree-box')"), True)

    check("no JS page errors", errors == [])


if __name__ == "__main__":
    run(test)
