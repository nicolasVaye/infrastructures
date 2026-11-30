"""Rack fine placement: arrow keys + on-screen pad + coalesced Ctrl+Z.

A rack SELECTED on the /dcim/racks plan (or in the tree) must nudge 10 cm
per arrow key, 1 m with Shift. The successive presses of one streak
coalesce into a SINGLE Ctrl+Z entry (undo restores the pre-streak
placement, not one 10 cm step at a time). The property panel carries a
D-pad for tablets — it must drive the same path.

Preconditions: admin, "Salle A1" WITH dimensions (the seed sets them —
a fresh CI database needs make seed-dcim first).
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, free_spot,
                  login_token, nav, open_admin, room_with_dims)


def _rack(tok, name):
    return next(r for r in api("GET", "/dcim/racks", tok=tok)
                if r["name"] == name)


def _wait_rack(tok, name, pred, timeout=12.0):
    """Poll the API until the rack matches ``pred`` (the nudge PATCH is an
    async round trip — a fixed sleep races on slow CI runners and reads the
    pre-PATCH value, which showed up as a phantom '0.0' failure)."""
    import time as _t
    end = _t.time() + timeout
    last = _rack(tok, name)
    while _t.time() < end:
        if pred(last):
            return last
        _t.sleep(0.3)
        last = _rack(tok, name)
    return last




def test(page) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    model = api("GET", "/dcim/rack-models", tok=tok)[0]
    X0, Y0 = free_spot(tok, room, model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": model["id"],
        "name": "zz-nudge", "x_m": X0, "y_m": Y0})
    X0, Y0 = rack["x_m"], rack["y_m"]
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"])
        click_tree_row(page, "zz-nudge")

        # Arrow keys: 3 presses RIGHT = +0.3 m, one UP = -0.1 m.
        for _ in range(3):
            page.keyboard.press("ArrowRight")
            sleep(0.3)
        page.keyboard.press("ArrowUp")
        r = _wait_rack(tok, "zz-nudge",
                       lambda r: round(r["x_m"] - X0, 2) == 0.3
                       and round(r["y_m"] - Y0, 2) == -0.1)
        check("3 arrows right = +0.3 m",
              round(r["x_m"] - X0, 2), 0.3)
        check("arrow up = -0.1 m",
              round(r["y_m"] - Y0, 2), -0.1)

        # Shift+arrow = 1 m (explicit down/up: press("Shift+ArrowDown") is
        # the form that lost the modifier once on the CI runner).
        page.keyboard.down("Shift")
        page.keyboard.press("ArrowDown")
        page.keyboard.up("Shift")
        r = _wait_rack(tok, "zz-nudge",
                       lambda r: round(r["y_m"] - (Y0 - 0.1), 2) == 1.0)
        check("shift+arrow down = 1 m",
              round(r["y_m"] - (Y0 - 0.1), 2), 1.0)

        # Ctrl+Z UNDOES THE WHOLE STREAK in one press (coalescing).
        page.keyboard.press("Control+z")
        r = _wait_rack(tok, "zz-nudge",
                       lambda r: (round(r["x_m"], 2), round(r["y_m"], 2))
                       == (round(X0, 2), round(Y0, 2)))
        check("Ctrl+Z restores the pre-streak placement",
              (round(r["x_m"], 2), round(r["y_m"], 2)),
              (round(X0, 2), round(Y0, 2)))

        # The property panel D-pad drives the same path (no keyboard
        # needed — tablets): one click LEFT = -0.1 m. Click with retry:
        # right after the Ctrl+Z the view rebuilds and a click can land on
        # a stale element (lost click showed up as a phantom 0.0).
        def _pad_click(icon, pred):
            r = _rack(tok, "zz-nudge")
            for _ in range(3):
                if pred(r):
                    break
                page.locator("button", has_text=icon).first.click()
                r = _wait_rack(tok, "zz-nudge", pred, timeout=4.0)
            return r

        pad = page.locator("button",
                           has_text="keyboard_arrow_left")
        check("plan header carries the fine-placement pad",
              pad.count() >= 1, True)
        sleep(0.5)
        r = _pad_click("keyboard_arrow_left",
                       lambda r: round(r["x_m"] - X0, 2) == -0.1)
        check("pad button left = -0.1 m",
              round(r["x_m"] - X0, 2), -0.1)

        # preventDefault: with a rack SELECTED, arrows must NOT scroll
        # the plan space nor the sub-page. Force BOTH scrollers to a
        # non-zero position first: unchanged positions after the arrows
        # prove preventDefault (a 0-0-0 check would be vacuous when
        # nothing happens to be scrollable).
        page.evaluate("""() => {
            const plan = document.querySelector('.room-plan-scroll');
            if (plan) plan.scrollTop = 60;
            document.scrollingElement.scrollTop = 40;
        }""")
        sleep(0.3)
        scrolls = page.evaluate("""() => {
            const plan = document.querySelector('.room-plan-scroll');
            return {page: document.scrollingElement.scrollTop,
                    plan: plan ? plan.scrollTop : null};
        }""")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowUp")
        sleep(1.2)
        after = page.evaluate("""() => {
            const plan = document.querySelector('.room-plan-scroll');
            return {page: document.scrollingElement.scrollTop,
                    plan: plan ? plan.scrollTop : null};
        }""")
        check("arrows never scroll while a rack is selected",
              after, scrolls)

        # Pad step selector: switch to 1 m, a pad click moves 1 m. Wait for
        # aria-pressed="true" on the toggle — a click landing on a stale
        # element right after a refresh is silently lost (the pad then
        # stayed at 10 cm and retries accumulated bogus 0.1 steps).
        def _toggle_1m_active():
            return page.evaluate(
                "() => { const b = [...document.querySelectorAll('button')]"
                ".find(x => x.textContent.trim() === '1 m');"
                "return !!b && b.getAttribute('aria-pressed') === 'true'; }")

        for _ in range(3):
            page.locator("button", has_text="1 m").first.click()
            sleep(0.6)
            if _toggle_1m_active():
                break
        check("pad step toggle switched to 1 m", _toggle_1m_active(), True)
        sleep(0.5)
        x_before = _rack(tok, "zz-nudge")["x_m"]
        page.locator("button",
                     has_text="keyboard_arrow_right").first.click()
        r = _wait_rack(tok, "zz-nudge",
                       lambda r: round(r["x_m"] - x_before, 2) != 0.0)
        if round(r["x_m"] - x_before, 2) == 0.0:  # lost click: retry once
            page.locator("button",
                         has_text="keyboard_arrow_right").first.click()
            r = _wait_rack(tok, "zz-nudge",
                           lambda r: round(r["x_m"] - x_before, 2) != 0.0)
        check("pad at 1 m step moves 1 m",
              round(r["x_m"] - x_before, 2), 1.0)
    finally:
        for k in api("GET", "/dcim/racks", tok=tok):
            if k["name"] == "zz-nudge":
                api("DELETE", f"/dcim/racks/{k['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
