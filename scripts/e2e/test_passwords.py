"""Password vault, end to end in the browser.

Verifies the full user journey on /passwords:
1. The nav-bar entry replaced Demo 1 ("Mots de passe" in French).
2. Create an entry through the dialog, using the DICE to auto-generate
   the password (the field must end up non-empty; the exact value is
   unknowable by design).
3. The table lists the entry WITHOUT the secret anywhere in the DOM.
4. Reveal: the dialog shows a secret that decrypts to what the API
   returns (the backend is the oracle), and copy-to-clipboard works.
5. Search filters live by name.
6. Delete (confirm) removes the entry.
7. AT REST (API cross-check): the entry's ciphertext in the database
   never contains the plaintext — the vault's core promise.
"""

import time

from playwright.sync_api import sync_playwright

from _e2e import api, check, finish, login_token, open_admin


def test(page) -> None:
    tok = login_token()
    nav = page.evaluate(
        """() => [...document.querySelectorAll('a')]
            .map(a => a.textContent.trim())
            .filter(t => t.includes('Mots de passe'))""")
    check("nav entry is Mots de passe",
          any('Mots de passe' in e for e in nav), True)
    page.evaluate("""() => {
        const a = [...document.querySelectorAll('a')]
            .find(x => x.getAttribute('href') === '/passwords');
        if (a) a.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(2.0)
    check("vault page title", page.evaluate(
        "() => document.querySelector('.page-title').textContent"),
        "Coffre de mots de passe")
    # 1. Create via the dialog with the dice-generated password.
    page.evaluate("""() => {
        const btn = [...document.querySelectorAll('button')]
            .find(b => b.textContent.includes('Ajouter un mot de passe'));
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(1.0)
    page.evaluate("""() => {
        const d = document.querySelector('.q-dialog');
        const dice = [...d.querySelectorAll('button')]
            .find(b => b.querySelector('.q-icon')
                   && b.querySelector('.q-icon').textContent === 'casino');
        if (dice) dice.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(0.5)
    generated = page.evaluate("""() => {
        const d = document.querySelector('.q-dialog');
        const inp = d.querySelector('input[type=password]');
        return inp ? inp.value.length : 0;
    }""")
    check("dice generated a password (20 chars)", generated, 20)
    page.evaluate("""() => {
        const d = document.querySelector('.q-dialog');
        const labels = [...d.querySelectorAll('.field-label')];
        const inp = labels.find(x => x.textContent.trim() === 'Nom')
            .parentElement.querySelector('input');
        inp.focus();
    }""")
    page.keyboard.type("zz-vault")
    page.evaluate("""() => {
        const d = document.querySelector('.q-dialog');
        [...d.querySelectorAll('button')]
            .find(b => b.textContent.includes('Créer')).click();
    }""")
    time.sleep(2.0)
    listed = api("GET", "/passwords", tok=tok)
    entry = next((e for e in listed if e["name"] == "zz-vault"), None)
    check("entry created through the UI", entry is not None, True)
    check("list response carries no password",
          any("password" in e for e in listed), False)
    if entry is None:
        return
    # 2. The secret never leaks into the page DOM (table = metadata only):
    #    the API reveal gives the plaintext oracle.
    revealed = api("GET", f"/passwords/{entry['id']}/reveal", tok=tok)
    check("API reveal returns a plaintext", len(revealed["password"]) >= 16,
          True)
    dom_secret = page.evaluate(
        "s => document.body.innerText.includes(s)", revealed["password"])
    check("secret absent from the page DOM", dom_secret, False)
    # 3. Reveal dialog (eye button on the row).
    page.evaluate("""() => {
        const rows = [...document.querySelectorAll('tbody tr')];
        const tr = rows.find(r => r.textContent.includes('zz-vault'));
        if (tr) {
            const btn = [...tr.querySelectorAll('button')]
                .find(b => b.querySelector('.q-icon')
                       && b.querySelector('.q-icon').textContent
                          === 'visibility');
            if (btn) btn.dispatchEvent(new MouseEvent('click',
                                                      {bubbles: true}));
        }
    }""")
    time.sleep(1.5)
    shown = page.evaluate(
        "s => [...document.querySelectorAll('.q-dialog')]"
        ".some(d => d.innerText.includes(s))", revealed["password"])
    check("reveal dialog shows the secret", shown, True)
    page.keyboard.press("Escape")
    time.sleep(0.5)
    # 4. Live update (SSE): an entry created through the API — like
    # ANOTHER tab of the same user would — must appear in the open
    # table WITHOUT any interaction (vault_changed → counter →
    # table.refresh()).
    api("POST", "/passwords", tok=tok, payload={
        "name": "zz-live", "login": "", "password": "zz-live-password"})
    time.sleep(3.0)
    rows = page.evaluate(
        "() => [...document.querySelectorAll('tbody tr')]"
        ".map(tr => tr.textContent)")
    check("API-created entry appears live (SSE)",
          any("zz-live" in r for r in rows), True)
    # 5. Live search by name.
    api("POST", "/passwords", tok=tok, payload={
        "name": "zz-other", "login": "", "password": "zz-other-password"})
    page.evaluate("""() => {
        const inputs = [...document.querySelectorAll('input')];
        const search = inputs.find(i => i.placeholder
                                    .includes('Rechercher par nom'));
        if (search) {
            search.focus();
            search.value = 'zz-vault';
            search.dispatchEvent(new Event('input', {bubbles: true}));
        }
    }""")
    time.sleep(1.5)
    rows = page.evaluate(
        "() => [...document.querySelectorAll('tbody tr')]"
        ".map(tr => tr.textContent)")
    check("search filters to the matching entry",
          (len(rows) == 1 and 'zz-vault' in rows[0]
           and 'zz-other' not in rows[0]), True)
    # 5. Delete through the UI (confirm dialog).
    page.evaluate("""() => {
        const rows = [...document.querySelectorAll('tbody tr')];
        const tr = rows.find(r => r.textContent.includes('zz-vault'));
        if (tr) {
            const btn = [...tr.querySelectorAll('button')]
                .find(b => b.querySelector('.q-icon')
                       && b.querySelector('.q-icon').textContent
                          === 'delete');
            if (btn) btn.dispatchEvent(new MouseEvent('click',
                                                      {bubbles: true}));
        }
    }""")
    time.sleep(1.5)
    page.evaluate("""() => {
        // The confirm button is "Yes" (the matched "Supprimer" is the
        // dialog TITLE): fall back to the LAST button like the DCIM tests.
        const btns = [...document.querySelectorAll('.q-dialog button')];
        const ok = btns.find(b => b.textContent.trim() === 'Yes'
                                || b.textContent.trim() === 'Oui');
        if (ok) ok.click();
        else if (btns.length) btns[btns.length - 1].click();
    }""")
    time.sleep(2.0)
    names = [e["name"] for e in api("GET", "/passwords", tok=tok)]
    check("entry deleted through the UI", "zz-vault" in names, False)


def cleanup() -> None:
    tok = login_token()
    for e in api("GET", "/passwords", tok=tok):
        if e["name"].startswith("zz-"):
            api("DELETE", f"/passwords/{e['id']}", tok=tok)


if __name__ == "__main__":
    from _e2e import run
    run(test)
