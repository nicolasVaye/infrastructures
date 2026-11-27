"""Rack deletion is BLOCKED while devices are still racked in it.

Verifies the v7.90 rule from the user's point of view AND at the API level:
1. A rack containing one device cannot be deleted:
   - pressing Suppr with the rack selected shows the explanation toast and
     must NOT open the confirmation dialog (a dialog you cannot complete
     is noise);
   - the DELETE endpoint answers 409 with the reason.
2. After the device is unracked (moved back to stock), the same delete
   works — the guard is dynamic, not a cached flag.
"""

import json
import urllib.error
from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, cleanup_delete, click_tree_row, finish, login_token, nav, open_admin, free_spot, room_with_dims)


def test(page) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-blocked", "x_m": sx, "y_m": sy})
    dev = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-dev",
        "rack_id": rack["id"], "rack_position_start": 2})
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"], wait=15.0)
        click_tree_row(page, "zz-blocked", wait=15.0)
        # Suppr key: explanation toast, NO confirmation dialog.
        page.keyboard.press("Delete")
        sleep(2.0)
        st = page.evaluate("""() => ({
            toasts: [...document.querySelectorAll('.toast')].length,
            lastToast: ([...document.querySelectorAll('.toast')]
                .map(x => x.innerText.replace(/\\s+/g, ' ').trim()).join('||')
                || 'NONE').slice(0, 200),
            dialog: [...document.querySelectorAll('.q-dialog')].length})""")
        check("blocked toast shown", st["toasts"] >= 1, True)
        check("no confirm dialog", st["dialog"] > 0, False)
        still = len([r for r in api("GET", "/dcim/racks", tok=tok)
                     if r["name"] == "zz-blocked"])
        check("rack still there", still, 1)
        # API level: 409 with the reason.
        try:
            api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)
            check("API delete returns 409", "unexpectedly succeeded", "409")
        except urllib.error.HTTPError as e:
            detail = json.loads(e.read())["detail"]
            check("API delete returns 409", e.code, 409)
            check("409 names the blocker devices", "device" in detail, True)
        # Unrack the device, then the same delete succeeds.
        api("PATCH", f"/dcim/devices/{dev['id']}", tok=tok,
            payload={"rack_id": None})
        api("DELETE", f"/dcim/devices/{dev['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)
        left = len([r for r in api("GET", "/dcim/racks", tok=tok)
                    if r["name"] == "zz-blocked"])
        check("delete works after unrack", left, 0)
    finally:
        # The body may have consumed the fixtures already: 404 is fine.
        cleanup_delete(f"/dcim/devices/{dev['id']}", tok)
        cleanup_delete(f"/dcim/racks/{rack['id']}", tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
