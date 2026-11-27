"""Required fields in the EditDialog shell (regression).

Creating a rack without picking a MODEL used to POST anyway and surface
a RAW pydantic error ("int_type ... Input should be a valid integer").
The dialog shell now validates BEFORE the save: a small red label
appears under every empty required field, hides as soon as the field is
filled, and the save is not sent at all.
"""

import time

from _e2e import api, check, click_tree_row, login_token, nav


def test(page) -> None:
    tok = login_token()
    nav(page, "/dcim/sites")
    time.sleep(1.5)
    click_tree_row(page, "Salle A1")
    page.evaluate("""() => {
        const btn = [...document.querySelectorAll('button')].find(
            b => b.textContent.includes('Ajouter une baie'));
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(1.2)
    count_before = len(api("GET", "/dcim/racks", tok=tok))
    # Fill ONLY the name (the Save button is dirty-gated: on a
    # pristine empty form it is disabled and nothing can fire) ->
    # the REAL user bug: name filled, model missing, save -> the
    # red labels must show and no POST must leave.
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        const lbl = [...d.querySelectorAll('.field-label')]
            .find(x => x.textContent.trim() === 'Nom');
        const inp = lbl.nextElementSibling.querySelector('input');
        inp.focus();
    }""")
    page.keyboard.type("zz-req")
    time.sleep(0.5)
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        [...d.querySelectorAll('button')]
            .find(b => b.textContent.trim() === 'Créer').click();
    }""")
    time.sleep(2.5)
    state = page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        return {
            stillOpen: !!d,
            errors: [...document.querySelectorAll('.q-dialog .field-error')]
                .filter(e => getComputedStyle(e).display !== 'none'
                            && e.getBoundingClientRect().height > 0)
                .length,
            errorText: (document.querySelector(
                '.q-dialog .field-error') || {}).innerText || null,
        };
    }""")
    count_after = len(api("GET", "/dcim/racks", tok=tok))
    check("dialog stays open on missing required fields",
          state["stillOpen"], True)
    check("the red label shows exactly for the missing model",
          state["errors"], 1)
    check("label text is the localized mandate",
          state["errorText"], "Ce champ est obligatoire")
    check("no rack was created (save blocked)",
          count_after, count_before)
    # Fill the model -> its red label disappears.
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        const sels = [...d.querySelectorAll('.q-select')];
        if (sels[1]) sels[1].dispatchEvent(
            new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(0.7)
    page.evaluate("""() => {
        const item = document.querySelector('.q-menu .q-item');
        if (item) item.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(0.8)
    errors_now = page.evaluate(
    """() => [...document.querySelectorAll('.q-dialog .field-error')]
        .filter(e => getComputedStyle(e).display !== 'none'
                    && e.getBoundingClientRect().height > 0).length""")
    check("red labels clear once every required field is filled",
          errors_now, 0)
    # Emptying the name AGAIN re-shows its red label (the refresh
    # is bound to on_value_change, not only to the save click).
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        const lbl = [...d.querySelectorAll('.field-label')]
            .find(x => x.textContent.trim() === 'Nom');
        const inp = lbl.nextElementSibling.querySelector('input');
        inp.value = '';
        inp.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    time.sleep(0.8)
    back = page.evaluate(
    """() => [...document.querySelectorAll('.q-dialog .field-error')]
        .filter(e => getComputedStyle(e).display !== 'none'
                    && e.getBoundingClientRect().height > 0).length""")
    check("emptying the name re-shows its red label", back, 1)
    page.keyboard.press("Escape")

if __name__ == "__main__":
    from _e2e import run
    run(test)
