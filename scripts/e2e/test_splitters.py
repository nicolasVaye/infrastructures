"""Resize handles: full-height sidebar handle + click-to-collapse splitters.

- The sidebar collapse handle spans the FULL drawer height (top:0;
  bottom:0) — the whole right edge is the grab zone.
- The vertical splitters of the [tree | map/plan | panel] row already
  support DRAG; a simple CLICK now toggles the column between a very
  reduced minimum width (48 px + borders) and the width it had before
  collapsing (kept per side+page in __planPrevColW). The collapse is
  session-only (not POSTed); the restore is persisted again.
- A real drag still resizes live and persists via /dcim-plan-widths.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_splitters.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, login_token, nav, run  # noqa: E402

MINI = 50  # 48 px content + 2 px card borders


def _w(page, sel: str) -> int:
    return page.evaluate(
        "(sel) => Math.round(document.querySelector(sel)"
        ".getBoundingClientRect().width)", sel)


def _click_split(page, sel: str) -> None:
    b = page.evaluate(
        "(sel) => { const r = document.querySelector(sel)"
        ".getBoundingClientRect(); return {x: r.left + 3, y: r.top + r.height / 2}; }",
        sel)
    page.mouse.move(b["x"], b["y"])
    page.mouse.down()
    page.mouse.up()
    time.sleep(1.0)


def _hint_offcenter(page, box_sel: str):
    """Vertical distance between the restore icon's center and the
    collapsed strip's center (0 = perfectly centered)."""
    return page.evaluate("""(sel) => {
      const box = document.querySelector(sel);
      const hint = box && box.querySelector('.col-restore-hint');
      if (!box || !box.classList.contains('plan-collapsed') || !hint) return null;
      const b = box.getBoundingClientRect(), h = hint.getBoundingClientRect();
      return Math.abs((h.top + h.height / 2) - (b.top + b.height / 2));
    }""", box_sel)


def test(page, errors) -> None:
    tok = login_token()
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(2.0)

    # 1) sidebar handle covers the full drawer height
    h = page.evaluate("""() => {
      const hd = document.querySelector('.sidebar-collapse-handle');
      const dr = document.querySelector('.q-drawer--left');
      if (!hd || !dr) return null;
      return hd.getBoundingClientRect().height / dr.getBoundingClientRect().height;
    }""")
    check("sidebar handle spans the full drawer height", h > 0.95, True)

    # 2) click on the left splitter: tree -> mini strip -> previous width
    w0 = _w(page, ".racks-tree-box")
    _click_split(page, ".plan-vsplit-left")
    w1 = _w(page, ".racks-tree-box")
    check("click splitter-left collapses the tree to the mini width",
          w1 <= MINI + 4, True)
    strip = page.evaluate("""() => {
      const box = document.querySelector('.racks-tree-box');
      const hint = box.querySelector('.col-restore-hint');
      const othersHidden = [...box.children]
        .filter(c => !c.classList.contains('col-restore-hint'))
        .every(c => getComputedStyle(c).display === 'none');
      return {
        collapsed: box.classList.contains('plan-collapsed'),
        hintVisible: !!(hint && getComputedStyle(hint).display !== 'none'),
        contentHidden: othersHidden,
      };
    }""")
    check("collapsed tree shows the restore strip, content hidden",
          strip, {"collapsed": True, "hintVisible": True,
                  "contentHidden": True})
    off = _hint_offcenter(page, ".racks-tree-box")
    check("restore chevron vertically CENTERED in the left strip",
          off is not None and off < 8, True)
    prefs = (api("GET", "/me/ui-prefs", tok=tok) or {}).get("prefs") or {}
    check("collapse persisted in ui-prefs (dcim-collapsed-left-sites)",
          prefs.get("dcim-collapsed-left-sites"), True)
    # On a FRESH database the width pref was never POSTed: it is None (the
    # page renders the 340 default) — the invariant is "not overwritten by
    # the 48px mini", i.e. None or the pre-collapse width.
    check("last real width kept in ui-prefs (not overwritten by 48)",
          prefs.get("dcim-tree-width-sites") in (None, w0), True)

    # 2b) the collapsed strip SURVIVES a reload (persisted state)
    page.reload()
    time.sleep(2.5)
    nav(page, "/dcim/sites", settle=2.0)
    time.sleep(1.5)
    check("after reload: tree still collapsed to mini",
          _w(page, ".racks-tree-box") <= MINI + 4, True)
    check("after reload: restore strip visible",
          page.evaluate("""() => {
            const b = document.querySelector('.racks-tree-box');
            const h = b.querySelector('.col-restore-hint');
            return b.classList.contains('plan-collapsed')
              && h && getComputedStyle(h).display !== 'none';
          }"""), True)

    # 2c) clicking the STRIP itself (not the splitter) restores the width
    page.evaluate("""() => {
      const r = document.querySelector('.racks-tree-box .col-restore-hint')
        .getBoundingClientRect();
      const el = document.elementFromPoint(r.left + r.width/2, r.top + r.height/2);
      el.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(1.2)
    w2 = _w(page, ".racks-tree-box")
    check("click on the collapsed strip restores the previous tree width",
          w2, w0)
    prefs = (api("GET", "/me/ui-prefs", tok=tok) or {}).get("prefs") or {}
    check("restore persisted (dcim-collapsed-left-sites=false)",
          prefs.get("dcim-collapsed-left-sites"), False)

    # 3) same for the right splitter (property panel)
    p0 = _w(page, ".props-panel")
    _click_split(page, ".plan-vsplit-right")
    p1 = _w(page, ".props-panel")
    check("click splitter-right collapses the panel to the mini width",
          p1 <= MINI + 4, True)
    off = _hint_offcenter(page, ".props-panel")
    check("restore chevron vertically CENTERED in the right strip",
          off is not None and off < 8, True)
    _click_split(page, ".plan-vsplit-right")
    p2 = _w(page, ".props-panel")
    check("2nd click restores the previous panel width", p2, p0)

    # 4) a real DRAG still resizes live (shrink by 100 px, above the min)
    b = page.evaluate(
        "() => { const r = document.querySelector('.plan-vsplit-left')"
        ".getBoundingClientRect(); return {x: r.left + 3, y: r.top + r.height / 2}; }")
    page.mouse.move(b["x"], b["y"])
    page.mouse.down()
    page.mouse.move(b["x"] - 100, b["y"], steps=6)
    page.mouse.up()
    time.sleep(1.2)
    w3 = _w(page, ".racks-tree-box")
    check("drag still resizes the tree column live",
          w3, max(MINI, w0 - 100))
    prefs = (api("GET", "/me/ui-prefs", tok=tok) or {}).get("prefs") or {}
    check("drag width persisted per page (dcim-tree-width-sites)",
          prefs.get("dcim-tree-width-sites"), max(48, w0 - 100))

    # restore the default widths/flags for the other tests
    api("PUT", "/me/ui-prefs", {"dcim-tree-width-sites": 340,
                                "dcim-panel-width-sites": 320,
                                "dcim-collapsed-left-sites": False,
                                "dcim-collapsed-right-sites": False}, tok=tok)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
