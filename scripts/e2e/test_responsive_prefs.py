"""UI prefs are per-USER, not per-device — but the responsive layer must
prevent PC-stored widths from being applied on a narrow screen:

- under 1000 px the [tree | map/plan | panel] row STACKS (each area 100%,
  splitters hidden) — the stored dcim column widths are NOT applied;
- back on a wide screen the stored widths are restored;
- the plan height re-fits per viewport and self-heals back on wide;
- the sidebar drawer is overlay-mode below its 1024 breakpoint, width
  clamped 100-400.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_responsive_prefs.py
"""
from __future__ import annotations

import json
import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, click_tree_row, login_token, nav, run  # noqa: E402

JS = """() => {
  const q = s => document.querySelector(s);
  const r = el => el ? el.getBoundingClientRect() : null;
  const row = q('.plan-fullrow');
  const tree = q('.racks-tree-box');
  const panel = q('.props-panel');
  const space = row && row.querySelector(':scope > .plan-space');
  const drawer = q('.q-drawer--left');
  return {innerW: window.innerWidth,
          treeW: tree && Math.round(r(tree).width),
          panelW: panel && Math.round(r(panel).width),
          spaceW: space && Math.round(r(space).width),
          splits: [...document.querySelectorAll('.plan-vsplit')]
              .map(s => getComputedStyle(s).display),
          rowWrap: row && getComputedStyle(row).flexWrap,
          wrapH: (q('.room-plan-wrap') && Math.round(r(q('.room-plan-wrap')).height)) || null,
          canvasH: (q('.room-plan-canvas') && Math.round(r(q('.room-plan-canvas')).height)) || null,
          drawerW: drawer && Math.round(r(drawer).width)};
}"""


def test(page, errors) -> None:
    # Expected column widths come from the admin's PERSISTED prefs (a dev
    # DB may have dragged splitters — CI's fresh admin gets the 340/320
    # defaults); never hardcode them.
    prefs = (api("GET", "/me/ui-prefs", tok=login_token()) or {}).get("prefs") or {}
    exp_tree = prefs.get("dcim-tree-width-sites",
                         prefs.get("dcim-tree-width", 340))
    exp_panel = prefs.get("dcim-panel-width-sites",
                          prefs.get("dcim-panel-width", 320))
    page.set_viewport_size({"width": 1440, "height": 900})
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(1.5)
    click_tree_row(page, "Salle A1")  # plan mode
    page.wait_for_selector(".room-plan-wrap", timeout=10000)
    time.sleep(3.5)
    wide = page.evaluate(JS)
    print("wide:", json.dumps(wide))
    check(f"wide: stored column widths applied (tree {exp_tree}, panel {exp_panel})",
          wide["treeW"] == exp_tree and wide["panelW"] == exp_panel, True)
    check("wide: splitters visible, row not wrapped",
          wide["splits"] == ["block", "block"] and wide["rowWrap"] != "wrap",
          True)
    check("wide: plan canvas fits the wrap", wide["canvasH"] <= wide["wrapH"] + 2,
          True)

    # narrow: stored widths must NOT be applied
    page.set_viewport_size({"width": 800, "height": 900})
    time.sleep(4)
    page.wait_for_selector(".room-plan-wrap", timeout=8000)
    time.sleep(2)
    narrow = page.evaluate(JS)
    print("narrow:", json.dumps(narrow))
    check("narrow: columns stacked at 100% despite stored 340/320",
          narrow["treeW"] == narrow["innerW"] - 28
          and narrow["panelW"] == narrow["innerW"] - 28, True)
    check("narrow: splitters hidden, row wrapped",
          narrow["splits"] == ["none", "none"] and narrow["rowWrap"] == "wrap",
          True)
    check("narrow: plan still fits its (stacked) area",
          narrow["canvasH"] is not None and narrow["canvasH"] <= narrow["wrapH"] + 2,
          True)
    check("narrow: drawer overlay-mode, width within the 100-400 clamp",
          narrow["drawerW"] is None or 100 <= narrow["drawerW"] <= 400, True)

    # back to wide: stored widths and plan height restored
    page.set_viewport_size({"width": 1440, "height": 900})
    time.sleep(5)
    back = page.evaluate(JS)
    print("back to wide:", json.dumps(back))
    check("back to wide: stored column widths restored",
          back["treeW"] == exp_tree and back["panelW"] == exp_panel, True)
    check("back to wide: splitters visible again",
          back["splits"] == ["block", "block"], True)
    check("back to wide: plan height self-healed (canvas fits wrap again)",
          back["canvasH"] <= back["wrapH"] + 2
          and back["wrapH"] > narrow["wrapH"], True)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
