"""Add-room dialog (map right-click): the address spinner must clear.

The dialog opens instantly with coords; the reverse-geocoded address
fills the field in the background and the field carries a Quasar
'loading' spinner until then. Regression: the code called
``element.remove_props('loading')`` — a JS-only method in NiceGUI 3.18,
so Python raised AttributeError, swallowed by a bare ``except`` — and
the spinner stayed FOREVER next to the filled address. The fix uses
``props(remove='loading')``. This test fails on the old code (loading
still set once the address is filled).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_room_dialog_loading.py
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, login_token, nav, open_admin,
                  run)

STATE_JS = """() => {
    const f = document.querySelector('.q-dialog .q-field.address-area');
    if (!f) return null;
    const ta = f.querySelector('textarea');
    return {loading: f.classList.contains('q-field--loading'),
            spinner: !!f.querySelector('.q-spinner'),
            value: ta ? ta.value : ''};
}"""


def test(page, errors) -> None:
    tok = login_token()
    site = api("GET", "/dcim/sites", tok=tok)[0]
    nav(page, "/dcim/sites")
    page.wait_for_selector(".leaflet-container", timeout=15000)
    click_tree_row(page, site["name"])
    mbox = page.locator(".leaflet-container").bounding_box()
    cx, cy = int(mbox["x"] + mbox["width"] * 0.4), \
        int(mbox["y"] + mbox["height"] * 0.4)
    # synthetic contextmenu on the map container (Leaflet derives the
    # latlng from clientX/clientY) — same path as a real right-click
    page.evaluate("""(pt) => {
        const c = document.querySelector('.leaflet-container');
        c.dispatchEvent(new MouseEvent('contextmenu', {
            bubbles: true, cancelable: true,
            clientX: pt[0], clientY: pt[1]}));
    }""", [cx, cy])
    page.wait_for_selector(".q-dialog .q-field.address-area", timeout=8000)
    check("add-room dialog open with the address field",
          page.evaluate(
              "() => [...document.querySelectorAll('.q-dialog')]"
              ".some(d => d.innerText.includes('Ajouter une salle'))"),
          True)

    # wait until the reverse geocode has filled the address
    filled = False
    for _ in range(40):
        st = page.evaluate(STATE_JS)
        if st and st["value"]:
            filled = True
            break
        time.sleep(0.25)
    check("reverse-geocoded address filled in the background", filled, True)
    st = page.evaluate(STATE_JS) or {}
    check("spinner cleared once the address is filled (no q-field--loading)",
          st.get("loading"), False)
    check("no spinner element left in the field", st.get("spinner"), False)
    check("no JS page errors", errors == [])


if __name__ == "__main__":
    run(test)
