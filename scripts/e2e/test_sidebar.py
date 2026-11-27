"""Sidebar (nav-bar) collapse handle.

- The handle spans the FULL drawer height and is wide enough (16 px) for
  the chevron glyph to fit entirely (no truncated tip).
- Clicking it toggles icon-only (mini 56 px — hugs the icon size, icons
  centered) <-> standard 240 px; the width is persisted (sidebar-width).
- The collapsed drawer never shows a horizontal scrollbar (the handle
  sticks out 8 px beyond the content: overflow-x is hidden on the
  drawer content).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_sidebar.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, login_token, nav, run  # noqa: E402


def _click_handle(page) -> None:
    b = page.evaluate("""() => {
      const r = document.querySelector('.sidebar-collapse-handle')
        .getBoundingClientRect();
      return {x: r.left + 4, y: r.top + r.height / 2};
    }""")
    page.mouse.move(b["x"], b["y"])
    page.mouse.down()
    page.mouse.up()
    time.sleep(1.5)


def _state(page) -> dict:
    return page.evaluate("""() => {
      const d = document.querySelector('.q-drawer--left');
      const c = document.querySelector('.q-drawer--left .q-drawer__content');
      const h = document.querySelector('.sidebar-collapse-handle');
      const ic = h && h.querySelector('.sidebar-collapse-handle-icon');
      const dr = d.getBoundingClientRect(), hr = h.getBoundingClientRect();
      const ir = ic ? ic.getBoundingClientRect() : null;
      const icon = document.querySelector('.q-drawer .q-icon.text-2xl');
      const nr = icon ? icon.getBoundingClientRect() : null;
      return {
        drawerW: Math.round(dr.width),
        handleH: Math.round(hr.height), drawerH: Math.round(dr.height),
        overflowX: getComputedStyle(c).overflowX,
        iconFits: ir ? (ir.left >= hr.left - 0.5 && ir.right <= hr.right + 0.5)
                     : null,
        navIconOff: nr ? Math.abs((nr.left + nr.width / 2)
                                  - (dr.left + dr.width / 2)) : null,
        wide: document.body.classList.contains('sidebar-wide'),
      };
    }""")


def test(page, errors) -> None:
    tok = login_token()
    nav(page, "/dcim/sites", settle=2.5)
    time.sleep(2.0)
    w0 = _state(page)
    check("handle spans the full drawer height",
          w0["handleH"] >= w0["drawerH"] * 0.95, True)
    check("starts expanded (wide)", w0["wide"], True)

    # the handle must NOT paint over the active nav link's selection
    # pill: transparent background by default (opaque only on hover)
    nav_hl = page.evaluate("""() => {
      const h = document.querySelector('.sidebar-collapse-handle');
      const cs = getComputedStyle(h);
      const link = document.querySelector('.nav-link-active');
      if (!link) return null;
      // sample the pill's background at the handle's x-range: the pill
      // must be the topmost painted element there, not the handle
      const lr = link.getBoundingClientRect();
      const hr = h.getBoundingClientRect();
      const x = Math.min(hr.left + 2, lr.right - 1);
      const el = document.elementFromPoint(x, lr.top + lr.height / 2);
      return {bg: cs.backgroundColor,
              topAtPill: el ? !!(el.closest && el.closest('.nav-link-active'))
                              : null,
              overlap: hr.left < lr.right && hr.right > lr.left};
    }""")
    check("handle background transparent (selection pill shows through)",
          nav_hl and nav_hl["bg"], "rgba(0, 0, 0, 0)")
    check("handle overlaps the pill spatially but paints nothing over it",
          nav_hl and nav_hl["overlap"], True)

    _click_handle(page)  # collapse to mini
    w1 = _state(page)
    check("collapsed to the icon-hugging mini width (56)", w1["drawerW"], 56)
    check("no horizontal scrollbar possible (overflow-x hidden)",
          w1["overflowX"], "hidden")
    check("chevron fully inside the handle (not truncated)",
          w1["iconFits"], True)
    check("nav icon centered in the mini bar",
          w1["navIconOff"] is not None and w1["navIconOff"] < 6, True)
    check("labels hidden (not wide)", w1["wide"], False)
    prefs = (api("GET", "/me/ui-prefs", tok=tok) or {}).get("prefs") or {}
    check("mini width persisted (sidebar-width=56)",
          prefs.get("sidebar-width"), 56)

    _click_handle(page)  # expand back
    w2 = _state(page)
    check("click again restores the standard width (240)", w2["drawerW"], 240)
    check("wide again", w2["wide"], True)

    # regression v7.65 (reported on Firefox, same on Chrome): collapse the
    # nav-bar in a half-size window, then MAXIMIZE the window — QLayout
    # re-asserts .q-page-container's padding-left from the drawer MODEL
    # width on window resize and the page content detached from the mini
    # drawer (big empty gap). The splitter JS must re-assert its inline
    # width+padding from currentW on resize, in standard mode only.
    _PAD = """() => {
      const c = document.querySelector('.q-page-container');
      return {pl: getComputedStyle(c).paddingLeft,
              left: Math.round(document.querySelector('.q-page')
                                .getBoundingClientRect().left),
              dw: Math.round(document.querySelector('.q-drawer--left')
                                .getBoundingClientRect().width)};
    }"""
    _click_handle(page)  # collapse to mini again
    w3 = _state(page)
    check("collapsed again before the resize checks", w3["drawerW"], 56)
    page.set_viewport_size({"width": 2200, "height": 1000})  # "maximize"
    time.sleep(1.2)
    pad2 = page.evaluate(_PAD)
    check("after maximize: drawer still mini (56)", pad2["dw"], 56)
    check("after maximize: content glued to the drawer (no gap)",
          pad2["left"], pad2["dw"])
    # breakpoint round-trip (< 1024 = overlay mode, Quasar owns the width):
    # coming back must NOT resurrect the model width nor detach the content
    page.set_viewport_size({"width": 900, "height": 700})
    time.sleep(1.0)
    page.set_viewport_size({"width": 2200, "height": 1000})
    time.sleep(1.5)
    pad3 = page.evaluate(_PAD)
    check("after breakpoint round-trip: collapse survives (drawer 56)",
          pad3["dw"], 56)
    check("after round-trip: content still glued (no gap)",
          pad3["left"], pad3["dw"])
    page.set_viewport_size({"width": 1440, "height": 900})  # suite viewport
    time.sleep(1.0)
    _click_handle(page)  # expand back to 240
    w4 = _state(page)
    check("expanded again after the resize checks", w4["drawerW"], 240)

    api("PUT", "/me/ui-prefs", {"sidebar-width": 240}, tok=tok)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
