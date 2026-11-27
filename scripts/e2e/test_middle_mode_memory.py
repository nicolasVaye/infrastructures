"""The Carte/Plan toggle must NOT reset on every treeview click.

Rules (persisted per user in the UI prefs JSON, ONE KEY PER SELECTION
KIND: 'dcim-mode-room' / 'dcim-mode-rack' / 'dcim-mode-stock', with the
legacy global 'dcim-middle-mode' mirrored):
- clicking a ROOM restores the last mode the USER chose while a ROOM was
  selected (default 'plan');
- clicking a RACK (baie) restores the last mode chosen while a RACK was
  selected — INDEPENDENT of the room choice;
- each toggle change persists only the pref of the CURRENTLY selected
  kind, and the whole state survives a page reload (dcim-view blob).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_middle_mode_memory.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, click_tree_row, login_token, nav, run  # noqa: E402

MODE_JS = """() => ({
  plan: !!document.querySelector('.room-plan-host'),
  map: !!document.querySelector('.leaflet-container'),
  toggleVisible: !!document.querySelector('.plan-space .q-btn-toggle'),
})"""

TOGGLE_JS = """(label) => {
  const t = document.querySelector('.plan-space .q-btn-toggle');
  if (!t) return false;
  const btn = [...t.querySelectorAll('.q-btn')].find(
      b => (b.textContent || '').trim() === label);
  if (!btn) return false;
  btn.click();
  return true;
}"""


def mode(page):
    m = page.evaluate(MODE_JS)
    return 'plan' if m['plan'] else ('map' if m['map'] else '?')


def db_prefs() -> dict:
    """The admin's persisted UI-prefs blob — read through the API (portable:
    no docker exec, no hardcoded local path like the CI workspace)."""
    return (api("GET", "/me/ui-prefs", tok=login_token()) or {}).get("prefs") or {}


def test(page, errors) -> None:
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(1.5)

    # 1. room click, never toggled -> default plan
    check("Salle A1 row clicked", click_tree_row(page, "Salle A1", wait=15.0), True)
    time.sleep(2.5)
    check("room click (no pref yet) -> PLAN (historical default)",
          mode(page) == "plan", True)
    check("toggle visible when a room is selected",
          page.evaluate(MODE_JS)["toggleVisible"], True)

    # 2. user chooses CARTE -> map, and the choice is persisted
    check("toggle click on 'Carte' works",
          page.evaluate(TOGGLE_JS, "Carte"), True)
    time.sleep(2.5)
    check("after choosing Carte -> MAP", mode(page) == "map", True)
    time.sleep(1.0)
    check("pref persisted in backend users.ui_prefs",
          db_prefs().get("dcim-middle-mode") == "map", True)

    # 3. click ANOTHER room -> stays MAP (no reset to plan)
    check("Local Technique 2 row clicked", click_tree_row(page, "Local Technique 2", wait=15.0), True)
    time.sleep(2.5)
    check("clicking another room after choosing Carte -> still MAP",
          mode(page) == "map", True)

    # 4. click a RACK -> the RACK kind's own pref (default 'plan'),
    #    INDEPENDENT of the room's 'map' choice made in step 2
    check("rack A01 row clicked", click_tree_row(page, "A01", wait=15.0), True)
    time.sleep(2.5)
    check("clicking a rack (baie) -> RACK pref (plan default), not the room's map",
          mode(page) == "plan", True)

    # 4b. choose CARTE while the rack is selected -> rack pref becomes
    #     'map'; clicking the rack again restores MAP (rack memory),
    #     while rooms keep their own pref
    check("toggle click on 'Carte' with a rack selected",
          page.evaluate(TOGGLE_JS, "Carte"), True)
    time.sleep(2.5)
    check("after choosing Carte on a rack -> MAP", mode(page) == "map", True)
    time.sleep(1.0)
    check("rack pref persisted (dcim-mode-rack=map)",
          db_prefs().get("dcim-mode-rack") == "map", True)
    check("room pref untouched (dcim-mode-room still map from step 2)",
          db_prefs().get("dcim-mode-room") == "map", True)
    check("rack A01 row clicked again",
          click_tree_row(page, "A01", wait=15.0), True)
    time.sleep(2.5)
    check("re-click rack -> rack pref MAP restored", mode(page) == "map", True)

    # 5. click a room again -> back to the last USER mode (map)
    check("Salle A1 row clicked again",
          click_tree_row(page, "Salle A1", wait=15.0), True)
    time.sleep(2.5)
    check("clicking a room again -> last user mode (MAP)",
          mode(page) == "map", True)

    # 6. reload: the pref survives (session storage cookie) and the
    #    backend blob reloads it anyway on a fresh browser
    page.reload()
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(1.5)
    # After a reload the tree table loads via API — in CI it can appear
    # later than the fixed sleeps; wait for the row, and PROVE the room
    # got selected (the toggle only renders once a room is selected —
    # without this, 'mode == map' also passes when the click no-ops,
    # because 'map' is the fresh-state default, and the next toggle
    # click then fails with "toggle not found").
    check("Local Technique 2 row clicked after reload",
          click_tree_row(page, "Local Technique 2", wait=20.0), True)
    time.sleep(2.5)
    check("after reload, room click -> still MAP (persisted)",
          mode(page) == "map", True)
    check("toggle visible after reload + room click",
          page.evaluate(MODE_JS)["toggleVisible"], True)

    # 7. user switches back to Plan -> persisted, room click -> plan.
    #    WAIT for the pane to actually flip, with ONE retry: an event
    #    queued during the post-reload rebuild storm was once dropped by
    #    NiceGUI in CI — the click "worked" (button found) but no mode
    #    change and no pref write followed.
    check("toggle click on 'Plan' works",
          page.evaluate(TOGGLE_JS, "Plan"), True)
    try:
        page.wait_for_function(
            "() => !!document.querySelector('.room-plan-host')",
            timeout=8000)
    except Exception:
        page.evaluate(TOGGLE_JS, "Plan")  # retry once
        time.sleep(2.5)
    check("after choosing Plan -> PLAN", mode(page) == "plan", True)
    check("Salle A1 row clicked (pref=plan)",
          click_tree_row(page, "Salle A1", wait=15.0), True)
    time.sleep(2.5)
    check("room click with pref=plan -> PLAN", mode(page) == "plan", True)
    time.sleep(1.0)
    check("pref now 'plan' in backend",
          db_prefs().get("dcim-middle-mode") == "plan", True)

    # restore the default ('plan') for other tests' determinism
    page.evaluate(TOGGLE_JS, "Plan")
    time.sleep(2)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
