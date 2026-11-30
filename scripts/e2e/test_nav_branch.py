"""E2E regression: nav-bar branch — the CHEVRON toggles, the LABEL only navigates.

Bug: the whole branch entry (label included) was the toggle target, so
clicking "Dcim" to reach /dcim from a child page (e.g. /dcim/devices) both
navigated AND collapsed the submenu — the child links disappeared.

Expected now (scripts/e2e scenario of the report):
  1. deep link / child page /dcim/devices -> branch auto-opens (highlight
     expand), child link visible;
  2. REAL click on the /dcim label -> SPA navigates to /dcim and the branch
     STAYS OPEN;
  3. REAL click on the chevron -> branch closes; again -> opens;
  4. clicking the label while the branch is closed navigates WITHOUT
     reopening (fully decoupled).
"""

from _e2e import check, nav, run

_STATE = """() => {
  const a = document.querySelector('a[href="/dcim"]');
  const row = a.parentElement;  // the branch row (anchor is a direct child)
  const chev = row.querySelector('.sidebar-nav-branch-chevron');
  const box = [...row.parentElement.children]
    .find(c => c.classList.contains('sidebar-nav-children'));
  return {
    url: location.pathname,
    closed: box ? box.classList.contains('closed') : null,
    visible: box ? box.offsetParent !== null : false,
    chevron: chev ? chev.textContent.trim() : null,
  };
}"""


def _state(page) -> dict:
    return page.evaluate(_STATE)


def test(page, errors) -> None:
    nav(page, '/dcim/devices')
    page.wait_for_timeout(2500)
    st = _state(page)
    check('branche ouverte après deep-link enfant', st['closed'] is False and st['visible'], True)
    check('chevron = expand_more quand ouvert', st['chevron'], 'expand_more')

    # 2) click the LABEL (the link) -> navigate to /dcim, branch stays open
    page.locator('a[href="/dcim"]').click()
    page.wait_for_timeout(2500)
    st = _state(page)
    check('clic libellé -> url /dcim', st['url'], '/dcim')
    check('branche TOUJOURS ouverte après clic libellé', st['closed'] is False and st['visible'], True)

    # 3) the chevron alone toggles
    chev = page.locator('div.row:has(a[href="/dcim"]) .sidebar-nav-branch-chevron').first
    chev.click()
    page.wait_for_timeout(800)
    st = _state(page)
    check('clic chevron -> branche repliée', st['closed'], True)
    check('chevron = chevron_right quand fermé', st['chevron'], 'chevron_right')
    chev.click()
    page.wait_for_timeout(800)
    st = _state(page)
    check('reclic chevron -> branche dépliée', st['closed'], False)

    # 4) label click while closed: navigates, does NOT reopen
    page.locator('a[href="/dcim/devices"]').click()  # go to a child (auto-opens), then close
    page.wait_for_timeout(2000)
    chev.click()
    page.wait_for_timeout(800)
    page.locator('a[href="/dcim"]').click()  # parent label
    page.wait_for_timeout(2000)
    st = _state(page)
    check('clic libellé branche fermée -> url /dcim', st['url'], '/dcim')
    check('clic libellé ne rouvre PAS la branche', st['closed'], True)

    check('pas d erreur JS', not errors)


if __name__ == '__main__':
    run(test)
