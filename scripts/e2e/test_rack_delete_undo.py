"""Delete + Ctrl+Z: a deleted rack is recreated by the undo stack.

Covers the v7.89 undo-of-delete: the Suppr key opens the confirmation
dialog, confirming removes the rack, and Ctrl+Z recreates it THROUGH THE
UI (the undo stack replays a create with the captured payload — position
and status must survive).

Also checks the tablet layout fallback (768 px): the plan row wraps, the
two splitters are hidden and no horizontal scrollbar appears.
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, free_spot,
                  login_token, nav, open_admin, room_with_dims)


def test(page) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    model = api("GET", "/dcim/rack-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, model)
    rack0 = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": model["id"],
        "name": "zz-delundo", "x_m": sx, "y_m": sy})
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"], wait=15.0)
        click_tree_row(page, "zz-delundo", wait=15.0)
        page.keyboard.press("Delete")
        sleep(1.5)
        page.evaluate("""() => {
            const ok = [...document.querySelectorAll('.q-dialog button')]
                .find(x => x.textContent.includes('Supprimer')
                           || x.textContent.includes('Delete'));
            if (ok) ok.click();
            else {
                const btns = [...document.querySelectorAll('.q-dialog button')];
                if (btns.length) btns[btns.length - 1].click();
            }
        }""")
        sleep(2.5)
        n0 = len([r for r in api("GET", "/dcim/racks", tok=tok)
                  if r["name"] == "zz-delundo"])
        check("rack gone after Suppr+confirm", n0, 0)
        page.keyboard.press("Control+z")
        sleep(2.5)
        n1 = [r for r in api("GET", "/dcim/racks", tok=tok)
              if r["name"] == "zz-delundo"]
        check("rack recreated by Ctrl+Z", len(n1), 1)
        if n1:
            check("recreated at the same position",
                  (n1[0].get("x_m"), n1[0]["status"]),
                  (rack0["x_m"], "active"))
        # Tablet layout (768 px): wrap + no horizontal scroll + no splitters.
        page.set_viewport_size({"width": 768, "height": 1024})
        sleep(1.5)
        tab = page.evaluate("""() => ({
            wrap: getComputedStyle(document.querySelector('.plan-fullrow')).flexWrap,
            splitsHidden: [...document.querySelectorAll('.plan-vsplit')]
                .every(s => getComputedStyle(s).display === 'none'),
            noHScroll: document.documentElement.scrollWidth <= 770})""")
        check("tablet: plan row wraps", tab["wrap"], "wrap")
        check("tablet: splitters hidden", tab["splitsHidden"], True)
        check("tablet: no horizontal scroll", tab["noHScroll"], True)
    finally:
        for r in api("GET", "/dcim/racks", tok=tok):
            if r["name"] == "zz-delundo":
                api("DELETE", f"/dcim/racks/{r['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
