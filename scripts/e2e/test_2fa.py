"""Two-factor (TOTP) admin flow, end to end in the browser.

Verifies the whole 2FA/elevation chain as the user experiences it:
1. Enroll the admin through the API (setup -> enable with a live code
   computed here, same RFC 6238 parameters as the backend).
2. Reload the browser: the thin elevation gauge appears at the top of
   the sub-page (amber, "Admin elevation required", unlock button) —
   the browser session is NOT elevated even though the API session that
   enabled 2FA is (the super-power is per session).
3. An admin write from the blocked browser (create a rack) answers 403
   "Elevation required": the localized toast shows and the elevation
   dialog OPENS automatically.
4. A WRONG code keeps the dialog open with the error; the CORRECT code
   closes it and the gauge flips to green with the remaining minutes.
5. The same rack creation now succeeds (the browser session elevated).
6. Cleanup: 2FA is disabled through the API (clears every session's
   elevation), the zz-* rack is deleted — the account is left exactly
   as found, so the rest of the suite keeps working.

Preconditions: the admin account has 2FA DISABLED (login_token enforces
this at fixture time).
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import api, check, click_tree_row, finish, login_token, nav, open_admin, totp_code


def _gauge_state(page):
    """Label + entry visibility of the elevation gauge. The account
    dropdown mounts LAZILY (Quasar QMenu: no .q-menu in the DOM until
    opened) — open it first (no-op when already open), then read."""
    if page.locator(".q-menu:visible").count() == 0:
        page.evaluate("() => document.querySelector('.header-account-btn')"
                      ".dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        page.wait_for_selector(".q-menu:visible", timeout=8000)
    return page.evaluate("""() => {
        const labels = [...document.querySelectorAll('.q-menu p, .q-menu label, .q-menu div')].filter(
            x => x.children.length === 0
                && (x.textContent.includes('Élévation admin requise')
                    || x.textContent.includes('Débloquer les actions admin')
                    || x.textContent.includes('min restantes')));
        // the elevation entry is a ui.row (.account-menu-item), not a button
        const unlock = [...document.querySelectorAll('.q-menu .account-menu-item')]
            .find(b => b.textContent.includes('Débloquer les actions admin'));
        const btn = document.querySelector('.header-account-btn');
        return {label: labels.length ? labels[labels.length - 1].textContent : null,
                unlockVisible: !!unlock,
                gauge: btn ? btn.style.backgroundImage : null};
    }""")


def _elev_submit(page, elev_input, code: str) -> None:
    """Fill the elevation code and click 'Élever' — but ONLY once the
    button is enabled. EditDialog.track() keeps Save disabled until the
    field's value change has round-tripped to the server; in CI (browser
    in the job container, frontend reached via the gateway) clicking
    earlier silently does nothing: no API call, no toast, dialog open.
    That race is exactly a wrong-code check failing as
    stillOpen=True + errorToast=False while the later correct-code
    submit (button already enabled) succeeds."""
    elev_input.fill(code)
    page.wait_for_function(
        """() => {
            const d = [...document.querySelectorAll('.q-dialog')]
                .find(x => x.textContent.includes('Élévation admin'));
            if (!d) return false;
            const b = [...d.querySelectorAll('button')]
                .find(x => x.textContent.includes('Élever'));
            return !!(b && !b.disabled);
        }""", timeout=10000)
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.textContent.includes('Élévation admin'));
        [...d.querySelectorAll('button')]
            .find(b => b.textContent.includes('Élever')).click();
    }""")


def test(page) -> None:
    tok = login_token()
    room = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                if r["name"] == "Salle A1")
    model = api("GET", "/dcim/rack-models", tok=tok)[0]
    # 1. Enroll through the API (this session elevates on enable).
    secret = api("POST", "/auth/2fa/setup", tok=tok)["secret"]
    state = api("POST", "/auth/2fa/enable", tok=tok,
               payload={"code": totp_code(secret)})
    check("enrollment elevates the API session", state["elevated"], True)
    try:
        # 2. The browser session stays locked: reload to render the gauge
        #    (it only builds for admins whose 2FA is already on).
        page.reload()
        page.wait_for_selector(".page-title", timeout=15000)
        nav(page, "/dcim/sites")
        gauge = _gauge_state(page)
        # locked + 2FA on: the dropdown entry reads 'Débloquer les
        # actions admin' and the account button carries the full AMBER
        # gauge (rgba(245, 158, 11, ...))
        check("gauge locked: unlock entry label",
              gauge["label"], "Débloquer les actions admin")
        check("unlock entry visible", gauge["unlockVisible"], True)
        check("gauge locked: amber background",
              "245, 158, 11" in (gauge["gauge"] or ""), True)

        # 3. A blocked admin write: select the room first (the Add-rack
        #    button lives in the plan card header, only with a room
        #    selected), fill the form and Créer —
        #    the POST answers 403 "Elevation required", the localized
        #    toast shows and the elevation dialog opens by itself (the
        #    add-rack form stays open underneath, for the retry).
        def _add_dialog():
            return "[...document.querySelectorAll('.q-dialog')]" \
                   ".find(d => d.innerText.includes('Créer'))"

        click_tree_row(page, "Salle A1")
        page.evaluate("""() => {
            const btn = [...document.querySelectorAll('button')].find(
                b => b.textContent.includes('Ajouter une baie'));
            if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(1.5)
        page.evaluate("""() => {
            const d = [...document.querySelectorAll('.q-dialog')]
                .find(x => x.innerText.includes('Créer'));
            const sels = [...d.querySelectorAll('.q-select')];
            if (sels[1]) sels[1].dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(0.8)
        page.evaluate("""() => {
            const item = document.querySelector('.q-menu .q-item');
            if (item) item.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(0.5)
        page.evaluate("""() => {
            const d = [...document.querySelectorAll('.q-dialog')]
                .find(x => x.innerText.includes('Créer'));
            const inp = [...d.querySelectorAll('input')].find(i => !i.value);
            if (inp) inp.focus();
        }""")
        page.keyboard.type("zz-2fa")
        time.sleep(0.4)
        page.evaluate("""() => {
            const d = [...document.querySelectorAll('.q-dialog')]
                .find(x => x.innerText.includes('Créer'));
            [...d.querySelectorAll('button')]
                .find(b => b.textContent.includes('Créer')).click();
        }""")
        time.sleep(2.5)
        st = page.evaluate("""() => ({
            elevationDialog: [...document.querySelectorAll('.q-dialog')]
                .some(d => d.textContent.includes('Élévation admin')),
            errorToast: [...document.querySelectorAll('.toast')]
                .some(x => x.innerText.includes('élévation')
                           || x.innerText.includes('2FA'))})""")
        blocked = len([r for r in api("GET", "/dcim/racks", tok=tok)
                       if r["name"] == "zz-2fa"])
        check("blocked write created nothing", blocked, 0)
        check("403 opens the elevation dialog", st["elevationDialog"], True)
        check("localized elevation toast shown", st["errorToast"], True)

        # 4. Wrong code: the dialog stays open with the error toast.
        #    fill() REPLACES the field content (typing after focus would
        #    append to a previous attempt).
        elev_input = page.locator('.q-dialog', has_text='Élévation admin') \
            .locator('input')
        _elev_submit(page, elev_input, "000000")
        # Poll instead of a single read: the toast lives 4 s and CI
        # round-trips are slow — one fixed sleep can miss it entirely.
        wrong = {"stillOpen": False, "errorToast": False}
        for _ in range(12):
            wrong = page.evaluate("""() => ({
                stillOpen: [...document.querySelectorAll('.q-dialog')]
                    .some(d => d.textContent.includes('Élévation admin')),
                errorToast: [...document.querySelectorAll('.toast')]
                    .some(x => x.innerText.includes('Code invalide'))})""")
            if wrong["errorToast"]:
                break
            time.sleep(0.5)
        check("wrong code keeps the dialog open", wrong["stillOpen"], True)
        check("wrong code error toast", wrong["errorToast"], True)

        # Correct code: the dialog closes and the gauge flips green.
        _elev_submit(page, elev_input, totp_code(secret))
        try:
            page.wait_for_selector(
                ".q-dialog:has-text('Élévation admin')",
                state="detached", timeout=10000)
        except Exception:
            pass
        time.sleep(1.5)
        gauge = _gauge_state(page)
        check("gauge shows the countdown after elevation",
              "min restantes" in (gauge["label"] or ""), True)
        check("unlock entry relabeled after elevation",
              gauge["unlockVisible"], False)
        check("gauge elevated: green background",
              "34, 197, 94" in (gauge["gauge"] or ""), True)

        # 5. The add-rack form survived the 403: retry the SAME submit —
        #    the browser session is now elevated, the rack is created.
        dlg_open = page.evaluate("""() => [...document.querySelectorAll('.q-dialog')]
            .some(d => d.innerText.includes('Créer'))""")
        check("add-rack form still open for the retry", dlg_open, True)
        page.evaluate("""() => {
            const d = [...document.querySelectorAll('.q-dialog')]
                .find(x => x.innerText.includes('Créer'));
            [...d.querySelectorAll('button')]
                .find(b => b.textContent.includes('Créer')).click();
        }""")
        time.sleep(2.5)
        created = len([r for r in api("GET", "/dcim/racks", tok=tok)
                       if r["name"] == "zz-2fa"])
        check("rack created once elevated", created, 1)
    finally:
        for r in api("GET", "/dcim/racks", tok=tok):
            if r["name"] == "zz-2fa":
                api("DELETE", f"/dcim/racks/{r['id']}", tok=tok)
        # Leave the account exactly as found: 2FA off (clears every
        # session elevation), so the rest of the suite keeps working.
        api("POST", "/auth/2fa/disable", tok=tok,
            payload={"code": totp_code(secret)})


if __name__ == "__main__":
    from _e2e import run
    run(test)
