"""The /dcim/sites view state must survive navigation and reloads.

Persisted per user in the UI-prefs JSON blob (frontend set_ui_pref ->
PUT /me/ui-prefs -> users.ui_prefs):
- 'dcim-view': the treeview selection (site / room / rack / stock ids),
  the middle-pane mode actually shown, the tree folds;
- 'dcim-mode-room' / 'dcim-mode-rack' / 'dcim-mode-stock': the last
  Carte/Plan/Stock toggle choice PER SELECTION KIND (independent).

Rules:
- selecting a room in the tree, then going to /dcim/devices and back,
  keeps the SAME row selected and the SAME middle mode;
- selecting a stock, switching the middle pane to Carte, leaving and
  coming back keeps CARTE (not the stock view) and the stock row
  selected;
- the per-kind toggle choices are independent: a 'stock' choice on a
  stock does not leak into the room kind (and vice versa);
- a reload restores the same state (backend blob merged at login).

The fixtures are CREATED by the test (zz-persist-*) on a dimensioned
room — the suite must not depend on seed names (the CI database has its
own seed). Run: PW=... uv run --with playwright -- python
scripts/e2e/test_dcim_view_persist.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import (api, check, cleanup_delete, click_tree_row, login_token,  # noqa: E402
                  nav, room_with_dims, run)

MODE_JS = """() => ({
  plan: !!document.querySelector('.room-plan-host'),
  map: !!document.querySelector('.leaflet-container'),
  stock: !!document.querySelector('.stock-card-loose'),
})"""

SEL_JS = """([flag, text]) => {
  const tr = [...document.querySelectorAll('.racks-tree-box .dcim-table tbody tr')]
    .find(r => r.querySelector('.' + flag) && r.textContent.includes(text));
  return !!tr;
}"""

TOGGLE_JS = """(label) => {
  const t = document.querySelector('.plan-space .q-btn-toggle');
  if (!t) return false;
  const btn = [...t.querySelectorAll('.q-btn')].find(
      b => (b.textContent || '').trim() === label);
  if (!btn) return false;
  btn.click();
  return true;
}"""


def mode(page) -> str:
    m = page.evaluate(MODE_JS)
    return 'plan' if m['plan'] else ('map' if m['map'] else ('stock' if m['stock'] else '?'))


def db_prefs() -> dict:
    return (api("GET", "/me/ui-prefs", tok=login_token()) or {}).get("prefs") or {}


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    st1 = api("POST", "/dcim/stocks", tok=tok,
              payload={"room_id": room["id"], "name": "zz-persist-a"})
    st2 = api("POST", "/dcim/stocks", tok=tok,
              payload={"room_id": room["id"], "name": "zz-persist-b"})
    room_name = room["name"]
    try:
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(1.5)

        # 1. select a ROOM in the treeview -> persisted (default mode
        #    'plan' is reset by open_admin)
        check("room row clicked",
              click_tree_row(page, room_name, wait=15.0), True)
        time.sleep(2.5)
        check("room click -> PLAN (default pref)", mode(page) == "plan", True)
        check("room row flagged selected in the tree",
              page.evaluate(SEL_JS, ["room-sel-flag", room_name]), True)
        time.sleep(1.0)
        dv = db_prefs().get("dcim-view") or {}
        check("dcim-view.room persisted == fixture room id",
              dv.get("room"), room["id"])
        check("dcim-view.mode persisted == plan", dv.get("mode"), "plan")

        # 2. navigate away (/dcim/devices) and back -> same selection+mode
        nav(page, "/dcim/devices", settle=2.5)
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(2.5)
        check("back on /dcim/sites: room row STILL selected",
              page.evaluate(SEL_JS, ["room-sel-flag", room_name]), True)
        check("back on /dcim/sites: middle mode STILL plan",
              mode(page) == "plan", True)

        # 3. select a STOCK -> stock view, persisted (stock pref default
        #    'stock' is reset by open_admin)
        check("stock row clicked",
              click_tree_row(page, "zz-persist-a", wait=15.0), True)
        time.sleep(2.5)
        check("stock click -> STOCK view", mode(page) == "stock", True)
        check("stock row flagged selected in the tree",
              page.evaluate(SEL_JS, ["stock-sel-flag", "zz-persist-a"]), True)
        time.sleep(1.0)
        dv = db_prefs().get("dcim-view") or {}
        check("dcim-view.stock persisted", dv.get("stock"), st1["id"])
        check("dcim-view.mode persisted == stock", dv.get("mode"), "stock")

        # 4. user switches the middle pane to CARTE -> persisted as map
        check("toggle click on 'Carte' works",
              page.evaluate(TOGGLE_JS, "Carte"), True)
        time.sleep(2.5)
        check("after choosing Carte -> MAP", mode(page) == "map", True)
        time.sleep(1.0)
        dv = db_prefs().get("dcim-view") or {}
        check("dcim-view.mode now 'map' (stock kept)", dv.get("mode"), "map")
        check("dcim-view.stock still persisted", dv.get("stock"), st1["id"])
        check("stock-kind pref persisted (dcim-mode-stock=map)",
              db_prefs().get("dcim-mode-stock"), "map")

        # 5. leave and come back -> CARTE kept (NOT the stock view),
        #    stock row still selected
        nav(page, "/dcim/devices", settle=2.5)
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(2.5)
        check("back again: middle mode is MAP (not stock)",
              mode(page) == "map", True)
        check("back again: stock row STILL selected",
              page.evaluate(SEL_JS, ["stock-sel-flag", "zz-persist-a"]), True)

        # 6. full reload -> backend blob restores the same state
        page.reload()
        time.sleep(2.5)
        nav(page, "/dcim/sites", settle=2.5)
        time.sleep(2.5)
        check("after reload: MAP restored", mode(page) == "map", True)
        check("after reload: stock row STILL selected",
              page.evaluate(SEL_JS, ["stock-sel-flag", "zz-persist-a"]), True)

        # 7. the explicit CARTE choice is reused when selecting ANOTHER
        #    stock (stock-kind memory)
        check("another stock row clicked",
              click_tree_row(page, "zz-persist-b", wait=15.0), True)
        time.sleep(2.5)
        check("selecting another stock keeps MAP (stock-kind Carte reused)",
              mode(page) == "map", True)
        check("new stock row flagged selected",
              page.evaluate(SEL_JS, ["stock-sel-flag", "zz-persist-b"]), True)
        time.sleep(1.0)
        dv = db_prefs().get("dcim-view") or {}
        check("dcim-view.stock now the new stock, mode still 'map'",
              (dv.get("stock"), dv.get("mode")), (st2["id"], "map"))

        # 8. the explicit STOCK toggle choice is memorized too: picking
        #    'Stock' on a stock, then selecting ANOTHER stock, shows the
        #    stock view again (not the map)
        check("toggle click on 'Stock' works",
              page.evaluate(TOGGLE_JS, "Stock"), True)
        time.sleep(2.5)
        check("after choosing Stock -> STOCK view", mode(page) == "stock", True)
        time.sleep(1.0)
        check("stock-kind pref persisted as 'stock'",
              db_prefs().get("dcim-mode-stock"), "stock")
        check("first stock row clicked again",
              click_tree_row(page, "zz-persist-a", wait=15.0), True)
        time.sleep(2.5)
        check("selecting another stock after choosing Stock -> STOCK view",
              mode(page) == "stock", True)
        check("stock row flagged selected",
              page.evaluate(SEL_JS, ["stock-sel-flag", "zz-persist-a"]), True)
        dv = db_prefs().get("dcim-view") or {}
        check("dcim-view.stock back to first stock, mode 'stock'",
              (dv.get("stock"), dv.get("mode")), (st1["id"], "stock"))

        # 9. per-kind independence: the STOCK choice ('stock') must NOT
        #    leak into the ROOM kind — clicking the room shows the ROOM
        #    pref ('plan' default), then the stock again shows the
        #    STOCK pref
        check("room row clicked after stock choice",
              click_tree_row(page, room_name, wait=15.0), True)
        time.sleep(2.5)
        check("room click uses the ROOM pref (plan), independent of stock",
              mode(page) == "plan", True)
        check("stock row clicked again",
              click_tree_row(page, "zz-persist-a", wait=15.0), True)
        time.sleep(2.5)
        check("stock click uses the STOCK pref ('stock') -> STOCK view",
              mode(page) == "stock", True)
        check("no JS page errors", errors == [])
    finally:
        cleanup_delete(f"/dcim/stocks/{st1['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{st2['id']}", tok)
        # leave clean prefs for the other tests
        api("PUT", "/me/ui-prefs", {"dcim-view": None,
                                    "dcim-middle-mode": "plan",
                                    "dcim-mode-room": "plan",
                                    "dcim-mode-rack": "plan",
                                    "dcim-mode-stock": "stock"},
            tok=tok)


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
