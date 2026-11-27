"""Regression: the tree-view card must NEVER show a horizontal scrollbar,
at any card width. Root cause: Quasar's sort icon in the header cell
overflowed by ~2 px (span 12 px in an 8 px cell) -> .q-table__middle
(290 px) had scrollWidth 292 -> scrollbar at every width. Fixed by
making tree columns non-sortable (a tree's row order IS the hierarchy)
+ clipping header cells / hiding overflow-x on the tree's scroll area.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_tree_no_hscroll.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import (api, check, click_tree_row, login_token, nav,  # noqa: E402
                  run)

# Only the real scroll containers matter: tiny inline icons (chevrons)
# have scrollWidth > clientWidth but are clipped by td overflow:hidden
# and never produce a scrollbar.
OVERFLOW_JS = """(boxSel) => {
    const box = document.querySelector(boxSel);
    if (!box) return {err: 'no box ' + boxSel};
    const sels = ['.q-table__middle', 'table.q-table', '.sites-tree-scroll'];
    const bad = [];
    for (const sel of sels) {
        const el = box.querySelector(sel);
        if (el && el.scrollWidth > el.clientWidth + 1)
            bad.push({sel, cw: el.clientWidth, sw: el.scrollWidth});
    }
    return {bad};
}"""


def probe(page, label: str, box_sel: str) -> None:
    res = page.evaluate(OVERFLOW_JS, box_sel)
    if "err" in res:
        check(f"{label}: tree box present", False)
        return
    print(f"{label}: overflowing={res['bad']}")
    check(f"{label}: no horizontal overflow in tree card", res["bad"] == [])


def test(page, errors) -> None:
    # The tree card lives on the merged /dcim/sites page in BOTH middle
    # pane modes (map and plan): probe both at two viewport widths.
    tok = login_token()
    room = next((r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r.get("width_m") and r.get("length_m")), None)
    for width in (1200, 1900):
        page.set_viewport_size({"width": width, "height": 900})
        nav(page, "/dcim/sites", settle=3.0)
        time.sleep(1.5)
        probe(page, f"/dcim/sites map-mode @{width}px", ".racks-tree-box")
        if room is not None:
            click_tree_row(page, room["name"], settle=2.5)
            probe(page, f"/dcim/sites plan-mode @{width}px",
                  ".racks-tree-box")
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
