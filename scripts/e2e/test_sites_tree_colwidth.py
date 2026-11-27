"""Regression: the /dcim/sites tree's 'Baies' column (header starts with
B...) was fixed at 52 px while its header needs 70 px -> truncated to
'B...', and widening the tree card only grew the 'Nom' column. The
column now uses width: max(72px, 22%) — readable at any width AND
scaling with the card (table-layout: fixed -> % of the table width).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_sites_tree_colwidth.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import check, nav, run  # noqa: E402

TH_JS = """() => {
    const tree = document.querySelector('.dcim-sites-tree');
    if (!tree) return {err: 'no tree'};
    const table = tree.querySelector('table.q-table');
    const ths = [...tree.querySelectorAll('thead th')];
    return {
        tableW: Math.round(table.getBoundingClientRect().width),
        ths: ths.map(th => ({
            label: th.textContent.trim(),
            w: Math.round(th.getBoundingClientRect().width),
            truncated: th.scrollWidth > th.clientWidth + 1,
        })),
        middleOverflow: (() => {
            const m = tree.querySelector('.q-table__middle');
            return m && m.scrollWidth > m.clientWidth + 1;
        })(),
    };
}"""


def test(page, errors) -> None:
    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".dcim-sites-tree", timeout=15000)
    time.sleep(1.0)

    def baies(r):
        # the count column header is the localized "Nbre" (fr)
        return next(t for t in r["ths"] if t["label"] == "Nbre")

    r0 = page.evaluate(TH_JS)
    print("default width:", r0)
    b0 = baies(r0)
    check("sites tree: 'Nbre' header present", b0["label"] == "Nbre")
    check("sites tree: 'Nbre' header NOT truncated at default width",
          not b0["truncated"])
    check("sites tree: 'Nbre' column wide enough (>= 45 px)",
          b0["w"] >= 45)
    check("sites tree: no horizontal overflow at default width",
          not r0["middleOverflow"])

    # widen the tree card (what the splitter drag does) and re-measure
    page.evaluate("""() => {
        const tree = document.querySelector('.dcim-sites-tree');
        const card = tree.closest('.card') || tree.parentElement;
        card.style.width = '640px';
        card.style.flex = '0 0 640px';
    }""")
    page.wait_for_timeout(700)
    r1 = page.evaluate(TH_JS)
    print("widened to 640:", r1)
    b1 = baies(r1)
    check("sites tree: table actually widened", r1["tableW"] > r0["tableW"] + 200)
    check("sites tree: 'Nbre' column GREW when the card was widened",
          b1["w"] > b0["w"] + 40)
    check("sites tree: 'Nbre' header still NOT truncated when widened",
          not b1["truncated"])
    check("sites tree: no horizontal overflow when widened",
          not r1["middleOverflow"])

    # narrow but realistic card (splitter min is 180 px): the column
    # must stay readable there too
    page.evaluate("""() => {
        const tree = document.querySelector('.dcim-sites-tree');
        const card = tree.closest('.card') || tree.parentElement;
        card.style.width = '300px';
        card.style.flex = '0 0 300px';
    }""")
    page.wait_for_timeout(700)
    r2 = page.evaluate(TH_JS)
    print("narrowed to 300:", r2)
    b2 = baies(r2)
    check("sites tree: 'Nbre' header NOT truncated at 300px card",
          not b2["truncated"])
    check("sites tree: 'Nbre' column still >= 45 px at 300px card",
          b2["w"] >= 45)
    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
