"""Room address <-> map pin consistency (two directions).

1. MISMATCH MARKER: a room whose stored address forward-geocodes far
   (> 100 m) from its stored GPS point gets the address field in the
   right panel marked: class .address-mismatch (pastel orange
   background) + tooltip "Adresse non correspondante au lieu indiqué
   sur la carte".
2. ADDRESS EDIT MOVES THE ROOM: editing the address in the panel and
   saving re-geocodes it server-side (no coords in that payload) and the
   room MOVES on the map to the geocoded point; the mismatch marker
   disappears once address and pin agree again.

Fixture: a room pinned in PARIS with a VILLEURBANNE address (clearly
mismatched), then the panel address is edited to a LYON address.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_room_address_mismatch.py
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, login_token, nav, open_admin,
                  run)

# Paris (pin) vs Villeurbanne (address) -> mismatch; Lyon (new address)
# -> the room must move there.
PARIS = (48.8566, 2.3522)
ADDR_FAR = "ZAC des Serveurs, 69100 Villeurbanne"
ADDR_LYON = "Place Bellecour, 69002 Lyon"
LYON = (45.7579, 4.8320)

def _room(tok, rid):
    return next(r for r in api("GET", "/dcim/rooms", tok=tok)
                if r["id"] == rid)


MISMATCH_JS = """() => {
    const f = document.querySelector('.props-panel .q-field.address-area');
    if (!f) return {field: false};
    return {field: true,
            mismatch: f.classList.contains('address-mismatch'),
            bg: getComputedStyle(f.querySelector('.q-field__control')).backgroundColor};
}"""


def _wait_for(page, js, want, timeout=15.0):
    """Poll ``js`` until it returns ``want`` (or timeout -> last value)."""
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = page.evaluate(js)
        if last == want:
            return last, True
        time.sleep(0.5)
    return last, False


def test(page, errors) -> None:
    tok = login_token()
    site = api("POST", "/dcim/sites", tok=tok, payload={"name": "zz-mismatch"})
    room = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": site["id"], "name": "zz-mismatch-room",
        "kind": "room", "address": ADDR_FAR,
        "latitude": PARIS[0], "longitude": PARIS[1],
        "width_m": 8.0, "length_m": 12.0, "height_m": 3.2})
    try:
        # the create payload carries explicit coords: no geocoding, the
        # pin stays in Paris while the address says Villeurbanne
        r0 = _room(tok, room["id"])
        check("fixture: pin in Paris, address in Villeurbanne",
              (round(r0["latitude"], 4), r0["address"] == ADDR_FAR),
              (round(PARIS[0], 4), True))

        nav(page, "/dcim/sites")
        click_tree_row(page, "zz-mismatch-room")
        page.wait_for_selector(".props-panel .q-field.address-area",
                               timeout=10000)

        # 1. the address field gets marked (async cached geocode)
        st, ok = _wait_for(
            page,
            "() => { const f = document.querySelector("
            "'.props-panel .q-field.address-area'); return f ? "
            "f.classList.contains('address-mismatch') : null; }",
            True, timeout=20.0)
        check("mismatch: address field marked .address-mismatch", st, True)
        st2 = page.evaluate(MISMATCH_JS)
        check("mismatch: pastel orange background on the field control",
              st2.get("bg") not in (None, "rgba(0, 0, 0, 0)",
                                    "transparent"), True)
        # tooltip text is bound (hover shows it)
        page.locator(".props-panel .q-field.address-area").hover()
        time.sleep(1.0)
        tip = page.evaluate("""() => {
            // Quasar tooltips are position:fixed portals -> offsetParent
            // is always null; visibility = non-empty bounding rect.
            const tips = [...document.querySelectorAll('.q-tooltip')];
            const vis = tips.find(x => {
                const r = x.getBoundingClientRect();
                return r.width > 0 && r.height > 0
                    && getComputedStyle(x).visibility === 'visible'
                    && x.innerText.includes('carte');
            });
            return vis ? vis.innerText : null;
        }""")
        check("mismatch: tooltip 'adresse non correspondante...' shown",
              tip is not None and "non correspondante" in tip, True)
        page.mouse.move(10, 10)

        # 2. edit the address in the panel -> save -> the room MOVES to
        #    the geocoded point (backend re-geocodes, no coords sent)
        page.evaluate("""(addr) => {
            const ta = document.querySelector(
                '.props-panel .q-field.address-area textarea');
            ta.value = addr;
            ta.dispatchEvent(new Event('input', {bubbles: true}));
        }""", ADDR_LYON)
        time.sleep(0.6)
        page.evaluate("""() => {
            const btn = [...document.querySelectorAll('.props-panel button')]
                .find(b => b.textContent.includes('Enregistrer')
                           && !b.disabled);
            if (btn) btn.dispatchEvent(
                new MouseEvent('click', {bubbles: true}));
        }""")
        moved = None
        for _ in range(30):
            time.sleep(0.5)
            moved = _room(tok, room["id"])
            if moved["address"] == ADDR_LYON and moved["latitude"] is not None \
                    and abs(moved["latitude"] - PARIS[0]) > 1:
                break
        check("address edit moved the room (geocoded to Lyon)",
              (moved["address"] == ADDR_LYON,
               abs(moved["latitude"] - LYON[0]) < 0.02,
               abs(moved["longitude"] - LYON[1]) < 0.02),
              (True, True, True))

        # the marker is gone once address and pin agree again
        st, ok = _wait_for(
            page,
            "() => { const f = document.querySelector("
            "'.props-panel .q-field.address-area'); return f ? "
            "f.classList.contains('address-mismatch') : null; }",
            False, timeout=20.0)
        check("marker cleared after the address matched the new pin",
              st, False)

        check("no JS page errors", errors == [])
    finally:
        api("DELETE", f"/dcim/rooms/{room['id']}", tok=tok)
        api("DELETE", f"/dcim/sites/{site['id']}", tok=tok)


if __name__ == "__main__":
    run(test)
