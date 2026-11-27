"""Regression: changing a room's kind (room/datacenter) in the right-hand
props panel and saving must update the MAP PIN icon, not only the tree
icon. The map redraw is driven by _map_signature(), which used to ignore
``kind`` — the pin kept the old icon until a full map rebuild.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_room_kind_map_icon.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, login_token, nav, run  # noqa: E402

# room pin = amber pastille #f59e0b, datacenter pin = blue #3b82f6
AMBER, BLUE = "#f59e0b", "#3b82f6"

PIN_OF_LABEL_JS = """(labelText) => {
    const labels = [...document.querySelectorAll(
        '.leaflet-tooltip.room-name-label')];
    const lab = labels.find(l => l.textContent.trim() === labelText);
    if (!lab) return {err: 'no label ' + labelText};
    const lr = lab.getBoundingClientRect();
    let best = null, bestD = 1e9;
    for (const mk of document.querySelectorAll(
            '.leaflet-marker-icon:not(.site-label-anchor)')) {
        const r = mk.getBoundingClientRect();
        const d = Math.hypot(r.x + r.width / 2 - (lr.x - 10),
                             r.y + r.height / 2 - (lr.y + lr.height / 2));
        if (d < bestD) { bestD = d; best = mk; }
    }
    return {dist: Math.round(bestD),
            amber: best ? best.innerHTML.includes('%s') : null,
            blue: best ? best.innerHTML.includes('%s') : null};
}""" % (AMBER, BLUE)

TREE_ICON_JS = """(text) => {
    const rows = [...document.querySelectorAll('.racks-tree-box tbody tr')];
    const tr = rows.find(r => r.textContent.includes(text));
    if (!tr) return {err: 'no row ' + text};
    return {amber: tr.innerHTML.includes('%s'),
            blue: tr.innerHTML.includes('%s')};
}""" % (AMBER, BLUE)


TOGGLE_JS = """(label) => {
  const t = document.querySelector('.plan-space .q-btn-toggle');
  if (!t) return false;
  const btn = [...t.querySelectorAll('.q-btn')].find(
      b => (b.textContent || '').trim() === label);
  if (!btn) return false;
  btn.click();
  return true;
}"""


def _to_map(page) -> None:
    """Selecting a room auto-switches the middle pane to PLAN (the
    'dcim-middle-mode' pref, reset to 'plan' by open_admin) — the Leaflet
    map and its room labels are then UNMOUNTED and no pin can be read.
    Toggle back to CARTE (the toggle only renders while a room is
    selected) and wait for the label to be drawn."""
    assert page.evaluate(TOGGLE_JS, "Carte") is True, "Carte toggle not found"
    page.wait_for_selector(".leaflet-container", timeout=15000)
    page.wait_for_function(
        "() => [...document.querySelectorAll("
        "'.leaflet-tooltip.room-name-label')]"
        ".some(l => l.textContent.trim() === 'Salle A1')", timeout=15000)
    time.sleep(1.0)


def set_kind(page, label_fr: str) -> None:
    page.locator(".props-panel .q-select").first.click()
    page.wait_for_selector(".q-menu:visible .q-item", timeout=10000)
    page.locator(".q-menu:visible .q-item", has_text=label_fr).first.click()
    # Save is dirty-gated (EditDialog.track): wait until the select's
    # value change has round-tripped and ENABLED the button — in CI a
    # fixed sleep can click a still-disabled button (silent no-op, the
    # kind never changes, click times out after 30 s).
    page.wait_for_function("""() => {
        const b = [...document.querySelectorAll('.props-panel button')]
            .find(x => x.textContent.includes('Enregistrer'));
        return !!(b && !b.disabled);
    }""", timeout=10000)
    page.locator(".props-panel button", has_text="Enregistrer").first.click()
    time.sleep(4.0)  # save -> _patch_cache -> _refresh_sites -> map redraw


def test(page) -> None:
    try:
        _test(page)
    finally:
        # restore the suite-wide default middle mode (open_admin resets it
        # at browser start, but the Carte toggle above persisted 'map')
        api("PUT", "/me/ui-prefs", tok=login_token(),
            payload={"dcim-middle-mode": "plan"})


def _test(page) -> None:
    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".leaflet-container", timeout=15000)
    # select the room in the tree -> props panel shows the kind select
    page.evaluate("""() => {
        const rows = [...document.querySelectorAll('.racks-tree-box tbody tr')];
        const tr = rows.find(r => r.textContent.includes('Salle A1'));
        if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(3.0)
    page.wait_for_selector(".props-panel .q-select", timeout=10000)
    _to_map(page)  # room selected -> PLAN auto; pins only exist in CARTE

    # The SEED creates 'Salle A1' with kind='datacenter' (blue pin) in CI;
    # a local dev DB may hold it as 'room' (amber). Derive the expected
    # colors from the ACTUAL kind read through the API instead of
    # assuming the initial one.
    tok = login_token()
    room = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                if r["name"] == "Salle A1")
    initial_is_dc = (room.get("kind") or "room") == "datacenter"
    other_label = "Salle" if initial_is_dc else "Datacenter"
    initial_label = "Datacenter" if initial_is_dc else "Salle"
    exp_blue = lambda dc: dc          # noqa: E731 — readability
    exp_amber = lambda dc: not dc

    before = page.evaluate(PIN_OF_LABEL_JS, "Salle A1")
    print("pin before:", before, "(kind=%s)" % room.get("kind"))
    check("pin matches initial kind before change",
          before.get("blue") is initial_is_dc
          and before.get("amber") is exp_amber(initial_is_dc))
    tree_before = page.evaluate(TREE_ICON_JS, "Salle A1")
    check("tree icon matches initial kind before change",
          tree_before.get("blue") is initial_is_dc
          and tree_before.get("amber") is exp_amber(initial_is_dc))

    # flip to the other kind
    set_kind(page, other_label)
    after = page.evaluate(PIN_OF_LABEL_JS, "Salle A1")
    print("pin after:", after)
    check("pin flipped to the other kind after save",
          after.get("blue") is exp_blue(not initial_is_dc)
          and after.get("amber") is exp_amber(not initial_is_dc))
    tree_after = page.evaluate(TREE_ICON_JS, "Salle A1")
    check("tree icon flipped after save",
          tree_after.get("blue") is exp_blue(not initial_is_dc)
          and tree_after.get("amber") is exp_amber(not initial_is_dc))

    # revert (leave the DB as found)
    set_kind(page, initial_label)
    back = page.evaluate(PIN_OF_LABEL_JS, "Salle A1")
    print("pin back:", back)
    check("pin reverted to the initial kind",
          back.get("blue") is initial_is_dc
          and back.get("amber") is exp_amber(initial_is_dc))


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
