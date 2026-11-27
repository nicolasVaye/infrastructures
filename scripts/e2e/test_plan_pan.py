"""Background PAN of the 2D room plan: dragging the EMPTY plan area
(no rack block, no room edge under the cursor) scrolls it in X/Y like
a map. A rack drag or an edge drag keeps its own behavior, and the
click trailing a pan must NOT deselect the room/rack (the canvas
background click handler ignores it).

The scenario is GEOMETRY-INDEPENDENT on purpose: the plan area size
depends on the persisted splitter widths / plan height / sidebar width
of the database under test (dev vs CI), so the test zooms until the
canvas overflows enough in BOTH axes, then drags by a delta that is
guaranteed to fit, and asserts the scroll moved by EXACTLY that delta.
Likewise the rack used for the selection checks is a PLACED one —
created as a zz- fixture when the room has none (an unplaced rack has
no block on the plan).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_plan_pan.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import (api, check, cleanup_delete, click_tree_row, free_spot,
                  login_token, nav, room_with_dims, run)  # noqa: E402

_GEOM = """() => {
  const s = document.querySelector('.room-plan-scroll');
  if (!s) return null;
  return {sl: s.scrollLeft, st: s.scrollTop,
          maxsl: s.scrollWidth - s.clientWidth,
          maxst: s.scrollHeight - s.clientHeight};
}"""

_EMPTY_PT = """() => {
  const c = document.querySelector('.room-plan-canvas');
  const s = document.querySelector('.room-plan-scroll');
  if (!c || !s) return null;
  const cr = c.getBoundingClientRect();
  const sr = s.getBoundingClientRect();
  // visible part of the canvas inside the scroll viewport
  const v = {left: Math.max(cr.left, sr.left), top: Math.max(cr.top, sr.top),
             right: Math.min(cr.right, sr.right), bottom: Math.min(cr.bottom, sr.bottom)};
  if (v.right - v.left < 40 || v.bottom - v.top < 40) return null;
  const blocks = [...document.querySelectorAll('.room-plan-block')]
    .map(b => b.getBoundingClientRect());
  const cand = [
    [v.left + 12, v.top + 12], [v.right - 12, v.top + 12],
    [v.left + 12, v.bottom - 12], [v.right - 12, v.bottom - 12],
    [v.left + (v.right - v.left) * 0.5, v.top + (v.bottom - v.top) * 0.5],
    [v.left + (v.right - v.left) * 0.8, v.top + (v.bottom - v.top) * 0.2],
    [v.left + (v.right - v.left) * 0.2, v.top + (v.bottom - v.top) * 0.8],
  ];
  for (const [x, y] of cand) {
    if (blocks.some(r => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom)) continue;
    return {x, y};
  }
  return null;
}"""


def _zoom_in_until_overflow(page, need_x: int, need_y: int, max_clicks: int = 6) -> dict:
    """Click the plan's zoom-in button until the canvas overflows the scroll
    viewport by at least need_x / need_y (measured from the CURRENT scroll
    position, which a selection may have changed). Returns the last geom."""
    g = page.evaluate(_GEOM)
    clicks = 0
    while (g and (g["maxsl"] - g["sl"] < need_x or g["maxst"] - g["st"] < need_y)
           and clicks < max_clicks):
        page.evaluate("""() => {
          const b = [...document.querySelectorAll('.room-plan-host .q-btn')]
            .find(x => x.querySelector('.q-icon')
                   && x.querySelector('.q-icon').textContent === 'add');
          if (b) b.click();
        }""")
        clicks += 1
        time.sleep(1.2)
        g = page.evaluate(_GEOM)
    return g


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(1.5)
    check("room row clicked",
          click_tree_row(page, room["name"], wait=15.0), True)
    time.sleep(2.5)
    check("plan shown",
          page.evaluate("() => !!document.querySelector('.room-plan-host')"),
          True)

    # A PLACED rack of the room (an unplaced rack renders no block); create
    # a zz- one at a computed free spot when the room has none.
    rack = next((r for r in api("GET", "/dcim/racks", tok=tok)
                 if r["room_id"] == room["id"]
                 and r.get("x_m") is not None and r.get("y_m") is not None),
                None)
    created = None
    try:
        if rack is None:
            model = api("GET", "/dcim/rack-models", tok=tok)[0]
            x, y = free_spot(tok, room, model)
            created = api("POST", "/dcim/racks", tok=tok, payload={
                "room_id": room["id"], "rack_model_id": model["id"],
                "name": "zz-pan-rack", "x_m": x, "y_m": y})
            rack = created
            time.sleep(2.0)  # SSE repaint of the plan

        # select a rack: the pan must not deselect it afterwards
        page.wait_for_function(
            """(name) => [...document.querySelectorAll('.room-plan-block')]
                   .some(x => x.textContent.includes(name))""",
            arg=rack["name"], timeout=15000)
        check("rack block clicked", page.evaluate("""(name) => {
            const b = [...document.querySelectorAll('.room-plan-block')]
              .find(x => x.textContent.includes(name));
            if (b) { b.dispatchEvent(new MouseEvent('click', {bubbles:true})); return true; }
            return false;
        }""", rack["name"]), True)
        time.sleep(2.0)
        check("rack selected on plan",
              page.evaluate("() => !!document.querySelector('.room-plan-sel')"),
              True)

        # zoom until the canvas overflows enough in BOTH axes (the drag
        # deltas below must fit without clamping, whatever the pane sizes)
        g = _zoom_in_until_overflow(page, need_x=170, need_y=130)
        check("canvas overflows after zoom (scrollable)",
              bool(g) and (g["maxsl"] > 0 or g["maxst"] > 0), True)
        check("enough horizontal overflow for a 160 px pan",
              bool(g) and g["maxsl"] - g["sl"] >= 160, True)
        check("enough vertical overflow for a 120 px pan",
              bool(g) and g["maxst"] - g["st"] >= 120, True)

        # drag on the EMPTY canvas (a point not covered by any rack block)
        pt = page.evaluate(_EMPTY_PT)
        check("empty pan point found on the visible canvas", pt is not None, True)
        before = page.evaluate(_GEOM)
        page.mouse.move(pt["x"], pt["y"])
        page.mouse.down()
        page.mouse.move(pt["x"] - 160, pt["y"] - 120, steps=8)
        page.mouse.up()
        time.sleep(1.0)
        after = page.evaluate(_GEOM)
        check("pan moved scrollLeft by the drag delta",
              after["sl"] - before["sl"], 160)
        check("pan moved scrollTop by the drag delta",
              after["st"] - before["st"], 120)
        check("rack STILL selected after the pan (trailing click swallowed)",
              page.evaluate("() => !!document.querySelector('.room-plan-sel')"),
              True)

        # a drag that LEAVES the plan frame mid-gesture must stay coherent:
        # no anchor fighting the drag -> the scroll is stable once released
        # (recompute the empty point: the first pan moved the canvas under
        # the old viewport coordinates)
        pt = page.evaluate(_EMPTY_PT) or pt
        before2 = page.evaluate(_GEOM)
        page.mouse.move(pt["x"], pt["y"])
        page.mouse.down()
        # far outside the plan wrap (over the tree panel), still moving
        page.mouse.move(pt["x"] - 420, pt["y"] - 260, steps=10)
        page.mouse.up()
        time.sleep(0.3)
        a1 = page.evaluate(_GEOM)
        time.sleep(0.8)
        a2 = page.evaluate(_GEOM)
        check("pan leaving the frame still moved the scroll",
              (a1["sl"], a1["st"]) != (before2["sl"], before2["st"]), True)
        check("scroll STABLE after the gesture (no jitter when cursor left the frame)",
              a1, a2)
        check("rack STILL selected after the out-of-frame pan",
              page.evaluate("() => !!document.querySelector('.room-plan-sel')"),
              True)
        check("no JS page errors", errors == [])
    finally:
        if created is not None:
            cleanup_delete(f"/dcim/racks/{created['id']}", tok)


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
