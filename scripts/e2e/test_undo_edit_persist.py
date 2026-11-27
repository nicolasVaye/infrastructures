"""Ctrl+Z undo: edits, deletes (soft-delete restore) and PERSISTENCE.

v8.25: the undo stack moved from the per-page `state` dict to
app.storage.user (JSON descriptors, views/dcim/undo.py), so it survives
page reloads. Undo of a DELETE is now a RESTORE of the same row (the
backend soft-deletes: deleted_at), not a re-create with a new id.

Covers, through the real UI on /dcim/sites with a site selected:
1. renaming the site in the property panel, then Ctrl+Z -> old name back;
2. rename again, RELOAD the page, Ctrl+Z -> still undone (persistence);
3. deleting the site (confirm dialog), then Ctrl+Z -> same id back.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_undo_edit_persist.py
"""

from time import sleep

from _e2e import api, check, click_tree_row, login_token, nav, run


def _site_name(tok: str, sid: int) -> str | None:
    for s in api("GET", "/dcim/sites", tok=tok):
        if s["id"] == sid:
            return s["name"]
    return None


def _rename_in_panel(page, new_name: str) -> None:
    page.evaluate("""(name) => {
        const panel = document.querySelector('.props-panel');
        const inp = panel.querySelector('input');
        const setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value').set;
        setter.call(inp, name);
        inp.dispatchEvent(new Event('input', {bubbles: true}));
    }""", new_name)
    sleep(0.6)
    page.evaluate("""() => {
        const b = [...document.querySelectorAll('.props-panel button')]
            .find(x => /Enregistrer|Save/i.test(x.textContent) && !x.disabled);
        if (b) b.click();
    }""")
    sleep(1.5)


def test(page, errors) -> None:
    tok = login_token()
    site = api("POST", "/dcim/sites", tok=tok, payload={"name": "zz-undo"})
    sid = site["id"]
    try:
        nav(page, "/dcim/sites")
        click_tree_row(page, "zz-undo", wait=15.0)
        sleep(1.0)

        # 1) edit undo ------------------------------------------------------
        _rename_in_panel(page, "zz-undo-renamed")
        check("rename applied", _site_name(tok, sid), "zz-undo-renamed")
        page.keyboard.press("Control+z")
        sleep(2.0)
        check("Ctrl+Z restores the old name", _site_name(tok, sid), "zz-undo")

        # 2) persistence across a page reload -------------------------------
        _rename_in_panel(page, "zz-undo-renamed2")
        check("second rename applied", _site_name(tok, sid),
              "zz-undo-renamed2")
        page.reload(wait_until="domcontentloaded")
        sleep(2.5)
        # The persisted dcim-view may have ALREADY restored the site
        # selection after the reload — clicking the selected row would
        # TOGGLE it off (row click on a selected site = deselect).
        already = page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                'tr:has(td .site-sel-flag)')]
              .find(r => r.textContent.includes('zz-undo-renamed2'));
            return !!tr;
        }""")
        if not already:
            click_tree_row(page, "zz-undo-renamed2", wait=15.0)
        sleep(1.0)
        check("site still selected after reload (restored or clicked)",
              page.evaluate("""() => !!document.querySelector(
                  'tr:has(td .site-sel-flag)')"""), True)
        page.keyboard.press("Control+z")
        sleep(2.0)
        check("Ctrl+Z after reload still undoes (persistent stack)",
              _site_name(tok, sid), "zz-undo")

        # 3) delete undo = restore of the SAME row --------------------------
        page.evaluate("""() => {
            const b = [...document.querySelectorAll('.props-panel button')]
                .find(x => x.querySelector('.q-icon')
                    && x.querySelector('.q-icon').textContent === 'delete');
            if (b) b.click();
        }""")
        sleep(1.2)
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
        sleep(2.0)
        check("site gone after delete", _site_name(tok, sid) is None, True)
        page.keyboard.press("Control+z")
        sleep(2.0)
        back = [s for s in api("GET", "/dcim/sites", tok=tok) if s["id"] == sid]
        check("Ctrl+Z restores the deleted site", len(back), 1)
        if back:
            check("restored with the SAME id and name",
                  (back[0]["id"], back[0]["name"]), (sid, "zz-undo"))
        check("no JS page errors", errors == [])
    finally:
        # hard cleanup: restore first (if soft-deleted), then delete again
        api("POST", f"/dcim/sites/{sid}/restore", tok=tok)
        api("DELETE", f"/dcim/sites/{sid}", tok=tok)


if __name__ == "__main__":
    run(test)
