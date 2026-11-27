"""Tree rows must react to REAL clicks (selection, fold, plan).

Written after the v7.99 regression: the unified tree template attached a
conditional @click.stop on every row div, and Vue's .stop modifier runs
stopPropagation UNCONDITIONALLY — rowClick never fired, so clicking a
room or a rack in the Baies & salles tree did NOTHING (and the same class
of bug silently hit the sites tree selection). The older tests dispatched
synthetic clicks ON the <tr>, which bypasses inner divs entirely and
masked the regression — hence this file: every click here is a REAL
Playwright click on the row NAME (the inner <span>), the exact path a
user's mouse takes.

Coverage:
- /dcim/sites: click a site name -> selected (flag div painted by the
  row), click again -> deselected; click a room name -> room selected.
  The "add a room" action button on site rows must show the ROOM PICTO
  (an inline SVG, not a Material glyph).
- merged /dcim/sites: the middle pane auto-switches Carte <-> Plan
  (a room click shows the 2D plan, a site click returns to the map);
  a rack click selects the rack (flag) and the property panel carries
  its name.
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import api, check, finish, login_token, nav, open_admin


def _flag(page, cls):
    return page.evaluate(
        "(cls) => document.querySelectorAll('tr:has(td ." + cls + ")').length",
        cls)


def _click_name(page, text):
    """A REAL click on the row's name span — the true user path (a
    synthetic dispatch on the <tr> would bypass the inner divs)."""
    page.locator(f'.dcim-table tr:has-text("{text}") span', has_text=text) \
        .first.click()
    time.sleep(1.2)


def test(page) -> None:
    tok = login_token()
    site = api("GET", "/dcim/sites", tok=tok)[0]
    rooms = [r for r in api("GET", "/dcim/rooms", tok=tok)
             if r["site_id"] == site["id"]]
    room = rooms[0]

    # -- /dcim/sites: selection by real clicks + room picto button -------
    nav(page, "/dcim/sites")
    check("sites page starts in MAP mode (leaflet, no plan canvas)",
          page.evaluate("() => !!document.querySelector('.leaflet-container')"
                        + " && !document.querySelector('.room-plan-wrap')"),
          True)
    _click_name(page, site["name"])
    check("sites tree: site selected by real click",
          _flag(page, "site-sel-flag") >= 1, True)
    # The ACTIONS live in the PROPERTY PANEL now (the tree is a pure
    # selection box): a selected SITE shows the "Add room" button WITH
    # the room picto — check it WHILE the site is selected (the room
    # selection below swaps the panel's card).
    room_picto = page.evaluate("""(siteName) => {
        const panel = document.querySelector('.props-panel');
        if (!panel) return {err: 'no panel'};
        const rows = [...document.querySelectorAll(
            '.dcim-sites-tree tbody tr')];
        const tr = rows.find(r => r.textContent.includes(siteName));
        if (!tr) return {err: 'no site row'};
        const svg = panel.querySelector('button svg');
        return {
            svg: !!svg,
            btn: !![...panel.querySelectorAll('button')].find(
                b => b.textContent.includes('Ajouter une salle')),
            overflowX: (document.querySelector('.sites-tree-box')
                .scrollWidth || 0)
                - (document.querySelector('.sites-tree-box')
                   .clientWidth || 0),
        };
    }""", site["name"])
    check("panel's add-room button shows the room picto (inline SVG)",
          room_picto["svg"], True)
    check("panel carries the localized add-room button",
          room_picto["btn"], True)
    check("sites tree never overflows horizontally",
          room_picto["overflowX"], 0)
    _click_name(page, site["name"])
    check("sites tree: site deselected by 2nd click",
          _flag(page, "site-sel-flag"), 0)
    _click_name(page, room["name"])
    check("sites tree: room selected by real click",
          _flag(page, "room-sel-flag") >= 1, True)
    # The selected row also renders BOLD (weight 700 on its cells):
    # the tinted band alone was hard to see.
    fw = page.evaluate("""() => {
        const tr = document.querySelector(
            'tr:has(td .room-sel-flag)');
        return tr ? getComputedStyle(tr.querySelector('td')).fontWeight
                  : null;
    }""")
    check("selected tree row is bold", str(fw), "700")

    # -- merged page: the middle pane auto-switches Carte <-> Plan --------
    # (former /dcim/racks: selecting a room now shows its 2D plan in the
    # middle pane of /dcim/sites, with a Carte/Plan segmented toggle).
    # Re-navigating to /dcim/sites RESTORES the persisted view state
    # (dcim-view pref): the room selected above stays selected and the
    # middle pane stays in PLAN mode — no reset to the map.
    nav(page, "/dcim/sites")
    check("re-nav to /dcim/sites keeps PLAN mode (dcim-view restored)",
          page.evaluate("() => !!document.querySelector('.room-plan-wrap')"
                        + " && !document.querySelector('.leaflet-container')"),
          True)
    check("re-nav to /dcim/sites keeps the room row selected",
          _flag(page, "room-sel-flag") >= 1, True)
    # Room name click -> the 2D plan renders in the middle pane.
    _click_name(page, room["name"])
    check("room click switches the middle pane to PLAN mode",
          page.evaluate("() => !!document.querySelector('.room-plan-wrap')"
                        + " && !document.querySelector('.leaflet-container')"),
          True)
    check("Carte/Plan segmented toggle in the middle pane header",
          page.evaluate(
              "() => !!document.querySelector('.plan-space .q-btn-toggle')"),
          True)

    # Rack name click -> rack selected (flag) + panel shows its name.
    racks = api("GET", "/dcim/racks", tok=tok)
    rack = next((k for k in racks if k["room_id"] == room["id"]), None)
    if rack is None:
        print("    [racks] aucune baie dans la salle — clic baie sauté")
    else:
        _click_name(page, rack["name"])
        check("racks tree: rack click selects the rack",
              _flag(page, "rack-sel-flag") >= 1, True)
        panel = page.evaluate("""() => {
            const cards = [...document.querySelectorAll('.card-title')];
            return cards.length ? cards[cards.length - 1].textContent : null;
        }""")
        check("property panel carries the clicked rack name",
              panel, rack["name"])
        # Rack row TOOLTIP: hover the name span -> q-tooltip shows
        # "Baie <name> de type <status> — vide | N élément(s)". The
        # count comes from the API (devices with this rack_id); the
        # status is the FRENCH label (the admin UI runs in French).
        devs = api("GET", f"/dcim/devices?rack_id={rack['id']}", tok=tok)
        ndev = len(devs)
        fr_status = {"active": "actif", "reserved": "réservé",
                     "decommissioned": "hors service", "zrr": "ZRR"}
        page.locator(
            f'.racks-tree-box tr:has-text("{rack["name"]}") span',
            has_text=rack["name"]).first.hover()
        page.wait_for_selector(".q-tooltip:visible", timeout=4000)
        # querySelector could match an older hidden tooltip in the DOM —
        # read the VISIBLE one.
        tip = page.locator(".q-tooltip:visible").first.inner_text()
        ok_tip = (rack["name"] in tip
                  and fr_status[rack["status"]] in tip
                  and ("vide" in tip if ndev == 0
                       else f"{ndev}" in tip))
        check(f"rack row tooltip (name/status/count, {ndev} dev)",
              ok_tip, True)
        page.mouse.move(0, 0)
        time.sleep(0.5)

    # Site name click while in PLAN mode -> back to MAP mode.
    _click_name(page, site["name"])
    check("site click returns the middle pane to MAP mode",
          page.evaluate("() => !!document.querySelector('.leaflet-container')"
                        + " && !document.querySelector('.room-plan-wrap')"),
          True)


if __name__ == "__main__":
    from _e2e import run
    run(test)
