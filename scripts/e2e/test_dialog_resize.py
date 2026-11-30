"""E2E regression: opening a dialog must NOT resize the page when the
sidebar is collapsed (mini 56px).

Bug: QLayout re-asserts the page container's padding-left from the drawer
MODEL width (240) on layout updates that are not window resizes — opening a
dialog (body scroll-lock) is one of them. Result: drawer 56px + padding
240px → the page narrowed by 184px while the popup was open (and stayed
wrong after close). main.py now watches the container's inline style and
re-asserts the user's width.

Scenario: collapse the sidebar with the handle, open the "edit secret"
dialog on /job-secrets, assert padding-left stays 56px (dialog open AND
after close).

Selectors: no Quasar class here — the drawer carries data-testid=nav-drawer
(header.py), the page container is its nextElementSibling, the page is the
container's firstElementChild, dialogs expose role=dialog, icons are <i>.
"""

import time

from _e2e import api, check, login_token, nav, run

_MEASURE = """() => {
  const marked = document.querySelector('[data-testid=nav-drawer]');
  const drawer = marked ? (marked.closest('aside') || marked) : null;
  const wrap = drawer ? drawer.parentElement : null;
  const container = wrap ? wrap.nextElementSibling : null;
  const page = container ? container.firstElementChild : null;
  return {
    pad: container ? container.style.paddingLeft : null,
    drawerW: drawer ? Math.round(drawer.getBoundingClientRect().width) : null,
    pageW: page ? Math.round(page.getBoundingClientRect().width) : null,
    dialogOpen: !!document.querySelector('[role=dialog]'),
  };
}"""


def _collapse(page) -> None:
    b = page.evaluate("""() => {
      const r = document.querySelector('.sidebar-collapse-handle')
        .getBoundingClientRect();
      return {x: r.left + 4, y: r.top + r.height / 2};
    }""")
    page.mouse.move(b["x"], b["y"])
    page.mouse.down()
    page.mouse.up()
    time.sleep(1.5)


def test(page, errors) -> None:
    tok = login_token()
    api("POST", "/job-secrets",
        payload={"name": "zz-resize", "secret": "zz-resize-pw"}, tok=tok)
    try:
        page.set_viewport_size({"width": 1316, "height": 768})
        nav(page, "/job-secrets")
        time.sleep(3.0)
        _collapse(page)
        st = page.evaluate(_MEASURE)
        check("sidebar repliée à 56px", st["drawerW"], 56)
        check("padding-left = 56px avant popup", st["pad"], "56px")

        page.evaluate("""() => {
            const tr = [...document.querySelectorAll('tbody tr')]
              .find(r => r.textContent.includes('zz-resize'));
            [...tr.querySelectorAll('button')]
              .find(b => {
                const i = b.querySelector('i');
                return i && i.textContent === 'edit';
              })
              .click();
        }""")
        time.sleep(1.5)
        st = page.evaluate(_MEASURE)
        check("dialog ouvert", st["dialogOpen"], True)
        check("padding-left TOUJOURS 56px avec le dialog ouvert",
              st["pad"], "56px")
        check("page pas redimensionnée (1316-56)", st["pageW"], 1260)

        page.keyboard.press("Escape")
        time.sleep(1.2)
        st = page.evaluate(_MEASURE)
        check("dialog fermé", st["dialogOpen"], False)
        check("padding-left toujours 56px après fermeture", st["pad"], "56px")
        check("page toujours 1260px après fermeture", st["pageW"], 1260)
        check("pas d erreur JS", not errors)
    finally:
        for s in api("GET", "/job-secrets", tok=tok):
            if s["name"] == "zz-resize":
                api("DELETE", f"/job-secrets/{s['id']}", tok=tok)


if __name__ == "__main__":
    run(test)
