"""Ctrl+Z on /dcim/racks: rename, add and delete are all undoable.

The undo stack (v7.89+ concept, extended to the whole page) records every
object mutation done THROUGH THE UI; each Ctrl+Z pops one entry and
replays the inverse:
1. rename A01 -> "A01-x" then Ctrl+Z restores the name (edit undo);
2. create "zz-undo-add" through the dialog then Ctrl+Z deletes it
   (creation undo);
3. create "zz-undo-del" through the dialog, Suppr+confirm it, then TWO
   Ctrl+Z: the first undoes the delete (recreates), the second undoes
   the add (removes) — the stack is multi-level and in order.
"""

from time import sleep

from playwright.sync_api import sync_playwright

from _e2e import (api, check, click_tree_row, finish, login_token, nav,
                  open_admin)


def _add_rack_via_dialog(page, name: str) -> None:
    """Create a rack through the real dialog (room preselected by the
    tree state): pick the first rack model, type the name, confirm."""
    page.evaluate("""() => {
        const btn = [...document.querySelectorAll('button')].find(
            b => b.textContent.includes('Ajouter une baie'));
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    sleep(1.2)
    page.evaluate("""() => {
        const dlg = document.querySelector('.q-dialog');
        const sels = [...dlg.querySelectorAll('.q-select')];
        if (sels[1]) sels[1].dispatchEvent(new MouseEvent('click',
                                                          {bubbles: true}));
    }""")
    sleep(0.8)
    page.evaluate("""() => {
        const item = document.querySelector('.q-menu .q-item');
        if (item) item.dispatchEvent(new MouseEvent('click',
                                                    {bubbles: true}));
    }""")
    sleep(0.5)
    page.evaluate("""() => {
        const dlg = document.querySelector('.q-dialog');
        const inp = [...dlg.querySelectorAll('input')].find(i => !i.value);
        if (inp) inp.focus();
    }""")
    page.keyboard.type(name)
    sleep(0.4)
    page.evaluate("""() => {
        const dlg = document.querySelector('.q-dialog');
        const btn = [...dlg.querySelectorAll('button')].find(
            b => b.textContent.includes('CRÉER')
                || b.textContent.includes('Créer'));
        if (btn) btn.click();
    }""")
    sleep(2.5)


def _count_racks(tok, name: str) -> int:
    return len([r for r in api("GET", "/dcim/racks", tok=tok)
                if r["name"] == name])


def _cleanup(tok) -> None:
    """The last check intentionally leaves ONE recreated zz-undo-del:
    without a sweeping cleanup the NEXT run starts with a leftover,
    clicks the WRONG row and every count is off by one (idempotence is
    a suite convention, cf. test_2fa/test_passwords)."""
    for k in api("GET", "/dcim/racks", tok=tok):
        if k["name"].startswith("zz-undo-"):
            api("DELETE", f"/dcim/racks/{k['id']}", tok=tok)


def test(page) -> None:
    tok = login_token()
    _cleanup(tok)
    try:
        _run(page, tok)
    finally:
        _cleanup(tok)


def _run(page, tok) -> None:
    nav(page, "/dcim/sites")
    click_tree_row(page, "Salle A1")
    click_tree_row(page, "A01")
    # 1. rename undo: focus the name field of the properties panel, append
    #    "-x", save, then Ctrl+Z must restore the original name.
    page.evaluate("""() => {
        const cards = [...document.querySelectorAll('.card.p-3')];
        const c = cards[cards.length - 1];
        const labels = [...c.querySelectorAll('.field-label')];
        const lbl = labels.find(x => x.textContent.trim() === 'Nom');
        const inp = lbl.nextElementSibling.querySelector('input');
        inp.focus();
    }""")
    page.keyboard.type("-x")
    sleep(0.5)
    page.evaluate("""() => {
        [...document.querySelectorAll('.props-panel button')]
            .find(b => b.textContent.includes('Enregistrer')).click();
    }""")
    sleep(2.0)
    a01 = next(r for r in api("GET", "/dcim/racks", tok=tok)
               if r["name"].startswith("A01"))
    check("rename applied", a01["name"], "A01-x")
    page.keyboard.press("Control+z")
    sleep(2.0)
    a01b = next(r for r in api("GET", "/dcim/racks", tok=tok)
                if r["id"] == a01["id"])
    check("rename undone by Ctrl+Z", a01b["name"], "A01")
    # 2. add undo: dialog creation, then Ctrl+Z removes the rack.
    _add_rack_via_dialog(page, "zz-undo-add")
    check("rack created via dialog", _count_racks(tok, "zz-undo-add"), 1)
    page.keyboard.press("Control+z")
    sleep(2.5)
    check("add undone by Ctrl+Z", _count_racks(tok, "zz-undo-add"), 0)
    # 3. delete undo: create, Suppr+confirm, then Ctrl+Z recreates.
    _add_rack_via_dialog(page, "zz-undo-del")
    click_tree_row(page, "zz-undo-del")
    page.keyboard.press("Delete")
    sleep(1.5)
    page.evaluate("""() => {
        const ok = [...document.querySelectorAll('.q-dialog button')]
            .find(b => b.textContent.includes('Supprimer')
                       || b.textContent.includes('Delete'));
        if (ok) ok.click();
        else {
            const btns = [...document.querySelectorAll('.q-dialog button')];
            if (btns.length) btns[btns.length - 1].click();
        }
    }""")
    sleep(2.5)
    check("rack deleted", _count_racks(tok, "zz-undo-del"), 0)
    page.keyboard.press("Control+z")
    sleep(2.5)
    check("delete undone by Ctrl+Z", _count_racks(tok, "zz-undo-del"), 1)


if __name__ == "__main__":
    from _e2e import run
    run(test)
