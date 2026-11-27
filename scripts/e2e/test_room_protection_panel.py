"""Room protection: a room holding racks cannot be deleted, from ANY path.

The v7.91 rule is enforced by three separate UI entry points that all
share the same backend guard (DELETE /dcim/rooms/{id} -> 409):
1. the "Supprimer" button on the room properties panel (/dcim/racks);
2. the remove action on the sites tree (/dcim/sites);
3. the API directly.
Each must refuse with the explanation toast and NO confirm dialog.
Also verifies the nav-bar entry is "Sites & salles" (the former
/dcim/racks page is merged into /dcim/sites since v8) and that assigning
hardware through the rack view works from the properties panel (dns).
"""

import json
import urllib.error
from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, login_token, nav,
                  open_admin)


def _try_delete_room_ui(page) -> dict:
    """Click the room's Supprimer button and report what happened."""
    page.evaluate("""() => {
        const cards = [...document.querySelectorAll('.card.p-3')];
        const c = cards[cards.length - 1];
        const btn = [...c.querySelectorAll('button')].find(
            x => x.textContent.includes('Supprimer'));
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    sleep(2.0)
    return page.evaluate("""() => ({
        blockedToast: [...document.querySelectorAll('.toast')]
            .some(x => x.innerText.includes('baie')),
        dialog: [...document.querySelectorAll('.q-dialog')].length})""")




def _room_with_dims(tok):
    """A room with a 2D plan - the seed's fixture name is NOT hardcoded
    (the dev database renamed it: 'Salle A1' -> 'Datacenter A1')."""
    room = next((r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r.get("width_m") and r.get("length_m")), None)
    assert room is not None, "no dimensioned room in the seed"
    return room


def test(page) -> None:
    tok = login_token()
    room = _room_with_dims(tok)
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    nav_entry = page.evaluate(
        """() => [...document.querySelectorAll('a')]
            .map(a => a.textContent.trim())
            .filter(t => t.toLowerCase().includes('salle'))""")
    check("nav entry is Sites & salles (merged page)",
          any("Sites & salles" in e for e in nav_entry), True)
    check("no /dcim/racks nav entry anymore",
          page.evaluate(
              "() => ![...document.querySelectorAll('a')]"
              ".some(a => a.getAttribute('href') === '/dcim/racks')"),
          True)
    try:
        # 1. room delete via the properties panel (racks page)
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"])
        title = page.evaluate("""() => {
            const cards = [...document.querySelectorAll('.card.p-3')];
            const c = cards[cards.length - 1];
            return c.querySelector('.card-title').textContent;
        }""")
        check("room panel selected", title, room["name"])
        st = _try_delete_room_ui(page)
        check("panel: blocked toast", st["blockedToast"], True)
        check("panel: no confirm dialog", st["dialog"] > 0, False)
        # 2. API level
        try:
            api("DELETE", f"/dcim/rooms/{room['id']}", tok=tok)
            check("API room delete returns 409", "unexpectedly ok", "409")
        except urllib.error.HTTPError as e:
            detail = json.loads(e.read())["detail"]
            check("API room delete returns 409", e.code, 409)
            check("409 names the blocker racks", "rack" in detail, True)
        # 3. same rule from the /dcim/sites PROPERTY PANEL delete
        #    (the tree is a pure selection box since the layout
        #    harmonization — the delete lives in the panel)
        nav(page, "/dcim/sites")
        page.evaluate("""(NAME) => {
            const rows = [...document.querySelectorAll('.dcim-table tbody tr')];
            const room = rows.find(tr => tr.textContent.includes(NAME));
            if (room) {
                room.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            }
        }""", room["name"])
        sleep(1.5)
        # A REAL click: a synthetic dispatchEvent on a q-btn does NOT
        # fire its handler (same fidelity rule as the tree rows).
        page.locator(".props-panel button",
                     has_text="Supprimer").first.click()
        sleep(2.0)
        st2 = page.evaluate("""() => ({
            blockedToast: [...document.querySelectorAll('.toast')]
                .some(x => x.innerText.includes('baie')),
            dialog: [...document.querySelectorAll('.q-dialog')].length})""")
        check("sites tree: blocked toast", st2["blockedToast"], True)
        check("sites tree: no confirm dialog", st2["dialog"] > 0, False)
        # 4. assign hardware from the rack properties panel: dns opens the
        #    rack VIEW (with its catalog); a chip click racks the device.
        dev = api("POST", "/dcim/devices", tok=tok, payload={
            "device_model_id": dev_model["id"], "hostname": "zz-assign",
            "status": "stock"})
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"])
        click_tree_row(page, "A01")
        page.evaluate("""() => {
            const cards = [...document.querySelectorAll('.card.p-3')];
            const c = cards[cards.length - 1];
            const btn = [...c.querySelectorAll('button')].find(
                x => x.querySelector('.q-icon')
                   && x.querySelector('.q-icon').textContent === 'dns');
            if (btn) btn.dispatchEvent(new MouseEvent('click',
                                                      {bubbles: true}));
        }""")
        sleep(1.5)
        opened = page.evaluate(
            """() => [...document.querySelectorAll('.q-dialog')]
                .some(d => d.innerText.includes('zz-assign'))""")
        check("rack view shows the stock catalog", opened, True)
        page.evaluate("""() => {
            const d = document.querySelector('.q-dialog');
            const chip = [...d.querySelectorAll('div')].find(
                x => x.style.cursor === 'grab'
                    && x.textContent.includes('zz-assign'));
            if (chip) chip.dispatchEvent(new MouseEvent('click',
                                                        {bubbles: true}));
        }""")
        sleep(2.5)
        d2 = api("GET", f"/dcim/devices/{dev['id']}", tok=tok)
        check("device racked via the view catalog",
              (d2.get("rack_id") is not None, d2["status"]),
              (True, "active"))
    finally:
        # dev may not exist if an early check failed — delete best-effort.
        for d in api("GET", "/dcim/devices", tok=tok):
            if d.get("hostname") == "zz-assign":
                api("DELETE", f"/dcim/devices/{d['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
