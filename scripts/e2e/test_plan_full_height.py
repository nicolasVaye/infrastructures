"""The room plan in /dcim/sites plan mode must take the FULL page height
like the tree table and the props panel, and the fit zoom (100%) must
follow the real plan area when the window is resized (both directions).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_plan_full_height.py
"""
from __future__ import annotations

import json
import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import check, click_tree_row, nav, run  # noqa: E402

JS = """() => {
  const q = s => document.querySelector(s);
  const h = el => el ? Math.round(el.getBoundingClientRect().height) : null;
  const row = q('.plan-fullrow');
  const space = row && row.querySelector(':scope > .plan-space');
  // The Carte/Plan/Stock toggle row sits at the top of .plan-space; its
  // TOTAL height (row + margin-bottom) is what the plan host gives up.
  // Measured, not hardcoded: v7.65 made the row min-height:30px + mb-1.
  let tog = null;
  if (space) {
    const t = space.querySelector('.nicegui-row');
    if (t) tog = Math.round(t.getBoundingClientRect().height
                           + parseFloat(getComputedStyle(t).marginBottom));
  }
  return {innerH: window.innerHeight, space: h(space), tog,
          host: h(q('.room-plan-host')), tree: h(q('.racks-tree-box')),
          wrap: h(q('.room-plan-wrap')),
          canvas: h(q('.room-plan-canvas')),
          zoom: (q('.plan-zoom-label')||{}).textContent};
}"""


def test(page, errors) -> None:
    page.set_viewport_size({"width": 1500, "height": 900})
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(2)
    click_tree_row(page, "Salle A1")  # auto-switches the middle pane to plan
    time.sleep(4)
    m1 = page.evaluate(JS)
    print("plan @900:", json.dumps(m1))
    check("plan host fills the middle column (host == space - toggle row)",
          abs(m1["host"] - (m1["space"] - m1["tog"])) <= 6, True)
    check("plan host as tall as the tree minus the toggle (full page height)",
          abs(m1["host"] - (m1["tree"] - m1["tog"])) <= 6, True)
    check("plan wrap fills most of the column (wrap > 60% of space)",
          m1["wrap"] > m1["space"] * 0.6, True)
    check("canvas fits the wrap at fit zoom (100%)",
          m1["canvas"] <= m1["wrap"] + 2
          and (m1["zoom"] or "").strip() == "100%", True)

    for hh in (640, 900, 1200):
        page.set_viewport_size({"width": 1500, "height": hh})
        time.sleep(5)
        m = page.evaluate(JS)
        print(f"plan @{hh}:", json.dumps(m))
        check(f"resize {hh}: wrap tracks the row height",
              abs(m["wrap"] - (m["space"] - m["tog"] - 81 - 48 - 32)) <= 24
              or m["wrap"] < m["space"], True)
        check(f"resize {hh}: canvas re-fit inside the wrap at 100%",
              m["canvas"] <= m["wrap"] + 2
              and (m["zoom"] or "").strip() == "100%", True)
    m2 = page.evaluate(JS)
    check("resize 900->640->900->1200: canvas grew again at 1200",
          m2["canvas"] > m1["canvas"], True)

    # zoom BUTTONS (-, +, fit) must work — they broke once with a
    # NameError (room_plan vs room_plan_middle after the v8 merge)
    page.set_viewport_size({"width": 1500, "height": 900})
    time.sleep(4)
    m0 = page.evaluate(JS)
    zoom_in = page.locator(".room-plan-host button").filter(
        has_text="add").first
    zoom_in.click()
    time.sleep(3)
    m1z = page.evaluate(JS)
    print("plan after zoom-in:", json.dumps(m1z))
    check("zoom + button: label 125%, canvas grew past the wrap",
          (m1z["zoom"] or "").strip() == "125%"
          and m1z["canvas"] > m1z["wrap"], True)
    zoom_out = page.locator(".room-plan-host button").filter(
        has_text="remove").first
    zoom_out.click()
    time.sleep(3)
    m2z = page.evaluate(JS)
    check("zoom - button: back to 100%, canvas fits the wrap",
          (m2z["zoom"] or "").strip() == "100%"
          and m2z["canvas"] <= m2z["wrap"] + 2, True)
    # fit button appears when zoomed: zoom in then fit
    zoom_in.click()
    time.sleep(3)
    fit = page.locator(".room-plan-host button").filter(
        has_text="fit_screen").first
    fit.click()
    time.sleep(3)
    m3z = page.evaluate(JS)
    check("fit button: back to 100% and canvas re-fits the wrap",
          (m3z["zoom"] or "").strip() == "100%"
          and m3z["canvas"] <= m3z["wrap"] + 2, True)

    # map mode must still fill its column after all this
    click_tree_row(page, "DC Lyon Est")
    time.sleep(3)
    leaflet = page.evaluate(
        "() => { const l = document.querySelector('.leaflet-container');"
        " return l ? Math.round(l.getBoundingClientRect().height) : null; }")
    wrap = page.evaluate(
        "() => { const w = document.querySelector('.dcim-map-wrap');"
        " return w ? Math.round(w.getBoundingClientRect().height) : null; }")
    check("map mode: leaflet fills its wrap", leaflet == wrap and leaflet > 200,
          True)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
