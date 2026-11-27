"""Roles tab descriptions must follow the LOCALE, not the DB seed.

The three catalog roles carry i18n keys (roles.desc.admin/...); the
roles table's `description` column is seeded ENGLISH and used to
OVERRIDE the locale (French UI showing "Full administration...").
The tab must render the localized text for the known roles; only an
unknown/custom role falls back to its stored description.
"""

import time

from _e2e import check, login_token, nav


def test(page) -> None:
    login_token()  # warm the API session
    nav(page, "/settings")
    time.sleep(2.5)
    page.evaluate("""() => {
        const tab = [...document.querySelectorAll('.q-tab')]
            .find(t => t.innerText.includes('Rôles'));
        if (tab) tab.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(2.0)   # lazy tab: the body builds on first activation
    txt = page.evaluate("() => document.body.innerText")
    check("admin role description localized",
          "Administration complète" in txt
          and "Full administration" not in txt, True)
    check("operator role description localized",
          "Peut soumettre et gérer des jobs" in txt, True)
    check("user role description localized",
          "lecture seule" in txt, True)


if __name__ == "__main__":
    from _e2e import run
    run(test)
