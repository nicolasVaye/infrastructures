"""Shared helpers for the DCIM end-to-end test suite (scripts/e2e/).

Every ``test_*.py`` here is a STANDALONE Playwright script that runs against
the LIVE docker-compose stack — it drives a real Chromium exactly like a
human would (clicks, keyboard, toasts) and cross-checks the REST API.
Unit tests (pytest) cannot see this layer: SSE repaints, undo stacks,
drag & drop and layout regressions only reproduce in a browser.

Conventions
-----------
- Run with ``make test-e2e`` (loops over every test_*.py, stops at the
  first failure). A single test: ``PW=... uv run --with playwright --
  python scripts/e2e/test_rack_dot.py``.
- The admin password comes from the ``PW`` environment variable
  (``make test-e2e`` reads SEED_ADMIN_PASSWORD from .env automatically).
- ``E2E_BASE`` / ``E2E_API`` override the frontend / backend URLs
  (defaults: http://localhost:8080 and http://127.0.0.1:8000).
- Tests create their own fixtures through the API (``zz-*`` names) and
  clean them up in ``finally`` — the suite is re-runnable on a live DB.
- Assertions go through ``check()``; the process EXITS NON-ZERO if any
  check failed or the browser reported a page error.

Test-writing pitfalls (learned the hard way, see AGENTS.md):
- The browser NORMALIZES inline colors (``#22c55e`` becomes
  ``rgb(34, 197, 94)``): never match a hex color in a ``[style*=...]``
  selector, always the rgb() form.
- In the rack view, the RACKED device blocks are ``cursor:grab`` too
  (admin drag) and carry the hostname + ``U<start>-<end>``: a catalog
  chip shows a bare height label (``nU``) and no ``U<a>-<b>`` text.
- NiceGUI re-emits events queued during a rebuild: give every click
  ~1.5-2.5 s to settle before probing the DOM.
- Selectors: NEW code targets ``tid('name')`` = ``[data-testid="name"]``
  (posed by frontend/app/ui_kit.py), NEVER a raw Quasar class (q-btn,
  q-dialog...) — the Quasar-selector count is ratcheted by
  frontend/app/tests/test_ui_conventions.py.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright

BASE = os.environ.get("E2E_BASE", "http://localhost:8080")
API = os.environ.get("E2E_API", "http://127.0.0.1:8000")

# The suite asserts against the FRENCH UI (the stack under test runs with
# the admin's language = fr): button labels, toasts and field labels are
# matched on French strings.
FAILURES: list[str] = []


def pw_password() -> str:
    """Admin password from the environment (make reads it from .env)."""
    pw = os.environ.get("PW") or os.environ.get("SEED_ADMIN_PASSWORD")
    if not pw:
        sys.exit("Set PW=<admin password> (or SEED_ADMIN_PASSWORD) first.")
    return pw


def api(method: str, path: str, payload=None, tok: str | None = None):
    """Synchronous REST call to the backend. Raises urllib HTTPError
    (409/422...) — callers that EXPECT an error wrap it in try/except."""
    headers = {"Content-Type": "application/json"}
    if tok:
        headers["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(
        API + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers=headers, method=method)
    with urllib.request.urlopen(req) as r:
        body = r.read()
    return json.loads(body) if body else None


def cleanup_delete(path: str, tok: str) -> None:
    """Best-effort DELETE for fixture cleanup: 404 = already consumed
    (a test body may delete its own fixture before the finally block),
    409 = still referenced by a soft-deleted row (left in the DB, the
    global soft-delete filter hides it from every list anyway)."""
    try:
        api("DELETE", path, tok=tok)
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 409):
            raise


def login_token() -> str:
    """API-only admin token (fixture setup / cross-checks)."""
    tok = api("POST", "/auth/login",
              {"username": "admin", "password": pw_password()})["access_token"]
    state = api("GET", "/auth/elevation", tok=tok)
    if state.get("enabled"):
        sys.exit("The admin account has 2FA enabled: the E2E fixtures "
                 "write through admin endpoints and would be blocked "
                 "(403 elevation required). Disable 2FA first — the "
                 "test_2fa.py scenario enables AND disables it itself.")
    return tok


def open_admin(p, errors: list | None = None):
    """Launch Chromium, log in as admin through the real /login page and
    return the ready-to-use page. ``errors`` collects JS page errors.

    The whole suite asserts the FRENCH UI (toasts, dialogs, statuses) —
    a fresh browser profile defaults to English (storage-less session,
    DEFAULT_LANGUAGE='en'). After login, switch the session's language
    once through the REAL /account select — skipped when the session
    already runs French (local runs against a profile that chose it).
    """
    # Deterministic suite: the persisted Carte/Plan pref must not leak
    # between test files (they share one database) — reset it to the
    # historical default ('plan') BEFORE the browser logs in, because
    # load_ui_prefs() merges the backend value into the session storage
    # exactly once, at login.
    try:
        api("PUT", "/me/ui-prefs", {"sidebar-width": 240,
                                    "dcim-middle-mode": "plan",
                                    "dcim-mode-room": "plan",
                                    "dcim-mode-rack": "plan",
                                    "dcim-mode-stock": "stock",
                                    "dcim-view": None,
                                    "dcim-collapsed-left-sites": False,
                                    "dcim-collapsed-right-sites": False,
                                    "dcim-collapsed-left-racks": False,
                                    "dcim-collapsed-right-racks": False},
            tok=login_token())
    except Exception:
        pass
    browser = p.chromium.launch()
    # Pin the locale: the login page now follows Accept-Language, and the
    # host's system locale may be French — the suite must log in through a
    # deterministic English page.
    page = browser.new_context(
        viewport={"width": 1440, "height": 900}, locale="en-US").new_page()
    if errors is not None:
        page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{BASE}/login", wait_until="networkidle")
    # scope to the login card: the page also has the language selector
    # (a QSelect renders a readonly focus-target <input>)
    ins = page.locator(".login-card input")
    ins.nth(0).fill("admin")
    ins.nth(1).fill(pw_password())
    # locale-proof: the primary button of the login card (whatever language)
    page.locator(".login-card button.button-primary").first.click()
    page.wait_for_selector(".page-title", timeout=15000)

    page.goto(f"{BASE}/account", wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    # The language select follows its 'Langue' field label; read its
    # CURRENT value and only open the menu when a switch is needed.
    current = page.evaluate("""() => {
        const labels = ['Langue', 'Language', 'Sprache'];
        const lbl = [...document.querySelectorAll('.field-label')]
            .find(x => labels.includes(x.textContent.trim()));
        if (!lbl) return null;
        const sel = lbl.parentElement.querySelector('.q-select');
        const txt = sel ? sel.querySelector('.q-select__text') : null;
        return {value: txt ? txt.textContent : null, sel: !!sel};
    }""")
    if current and current.get("sel") and "Fran" not in (current.get("value") or ""):
        page.evaluate("""() => {
            const labels = ['Langue', 'Language', 'Sprache'];
            const lbl = [...document.querySelectorAll('.field-label')]
                .find(x => labels.includes(x.textContent.trim()));
            const sel = lbl.parentElement.querySelector('.q-select');
            if (sel) sel.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""")
        page.wait_for_selector(".q-menu", timeout=5000)
        item = page.locator('.q-menu .q-item', has_text="Français").first
        item.click()
        page.wait_for_timeout(1000)

    return browser, page


def nav(page, href: str, settle: float = 2.5) -> None:
    """SPA-navigate by clicking the nav-bar anchor with this href
    (dispatched directly: works even when the branch is collapsed)."""
    page.evaluate("""(href) => {
        const a = [...document.querySelectorAll('a')]
            .find(x => x.getAttribute('href') === href);
        if (a) a.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""", href)
    time.sleep(settle)


def click_tree_row(page, text: str, settle: float = 2.0,
                   box: str = ".racks-tree-box", wait: float = 0.0) -> bool:
    """Click the tree/table row whose text contains ``text``. Returns
    True only if the row EXISTED and was clicked — a missing row is a
    silent no-op otherwise (after a reload the table can still be
    loading: pass wait=<seconds> to wait for the row first)."""
    if wait:
        page.wait_for_function(
            """([text, box]) => [...document.querySelectorAll(
                   box + ' .dcim-table tbody tr')]
                   .some(r => r.textContent.includes(text))""",
            arg=[text, box], timeout=int(wait * 1000))
    clicked = page.evaluate("""([text, box]) => {
        const rows = [...document.querySelectorAll(box + ' .dcim-table tbody tr')];
        const tr = rows.find(r => r.textContent.includes(text));
        if (tr) { tr.dispatchEvent(new MouseEvent('click', {bubbles: true})); return true; }
        return false;
    }""", [text, box])
    time.sleep(settle)
    return bool(clicked)


def open_equip(page, room_name: str, rack_name: str,
               wait: float = 15.0, settle: float = 2.5) -> bool:
    """v8.x: open the 'equip' middle-pane mode for a rack — select the room
    then the rack row in the /dcim/sites tree, then click the 'Équiper'
    segment of the Carte/Plan/Équiper toggle (the suite fixture keeps
    dcim-mode-rack='plan', so the rack row click lands in PLAN; the toggle
    switches to the pane view). Waits for .plan-space .rack-equip."""
    nav(page, "/dcim/sites")
    click_tree_row(page, room_name, wait=wait)
    ok = click_tree_row(page, rack_name, wait=wait)
    page.evaluate("""() => {
        const b = [...document.querySelectorAll(
            '.plan-space .q-btn-toggle .q-btn')]
            .find(x => /Équiper|Equip/.test(x.textContent));
        if (b) b.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    try:
        page.wait_for_function(
            "() => !!document.querySelector('.plan-space .rack-equip')",
            timeout=10000)
    except Exception:
        pass
    time.sleep(settle)
    return bool(ok) and bool(page.evaluate(
        "() => !!document.querySelector('.plan-space .rack-equip')"))


def room_with_dims(tok) -> dict:
    """A room with a 2D plan — the seed's fixture NAME is not hardcoded
    (a dev database may rename 'Salle A1'; the CI seed creates it as-is
    with 8.0 x 12.0 m)."""
    room = next((r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r.get("width_m") and r.get("length_m")), None)
    assert room is not None, "no dimensioned room in the seed"
    return room


def free_spot(tok, room: dict, model: dict):
    """First-fit placement (10 cm scan, same convention as the frontend
    _auto_place): hardcoded coordinates 422/409 as soon as the real
    room dims or existing racks differ from the pristine seed (e.g. the
    CI-seeded 'Salle A1' is 8.0 x 12.0 m — x_m=8.0 does not fit)."""
    racks = [r for r in api("GET", "/dcim/racks", tok=tok)
             if r["room_id"] == room["id"]
             and r.get("x_m") is not None and r.get("y_m") is not None]
    models = {m["id"]: m for m in api("GET", "/dcim/rack-models", tok=tok)}

    def fp(r):
        m = models.get(r["rack_model_id"], {})
        fw = (m.get("width_mm") or 600) / 1000
        fd = (m.get("depth_mm") or 1000) / 1000
        if (r.get("rotation") or 0) in (90, 270):
            fw, fd = fd, fw
        return fw, fd

    fw = (model.get("width_mm") or 600) / 1000
    fd = (model.get("depth_mm") or 1000) / 1000
    W, L = float(room["width_m"]), float(room["length_m"])
    boxes = [(r["x_m"], r["y_m"]) + fp(r) for r in racks]

    def hits(x, y):
        return any((x < bx + bw - 1e-6 and x + fw > bx + 1e-6)
                   and (y < by + bd - 1e-6 and y + fd > by + 1e-6)
                   for bx, by, bw, bd in boxes)

    def scan(margin):
        y = margin
        while y + fd <= L + 1e-6:
            x = margin
            while x + fw <= W + 1e-6:
                if not hits(x, y):
                    return round(x, 2), round(y, 2)
                x += 0.1
            y += 0.1
        return None

    spot = scan(1.0) or scan(0.0)
    if spot is None:
        raise AssertionError("no free spot in the room")
    return spot


def tid(name: str) -> str:
    """Playwright CSS selector for a ``data-testid`` posed via ``ui_kit``
    (frontend/app/ui_kit.py): ``tid('nb-add')`` -> ``[data-testid="nb-add"]``.

    Convention (enforced by frontend/app/tests/test_ui_conventions.py):
    NEW e2e selectors use ``tid(...)`` — never raw Quasar classes
    (q-btn, q-dialog...) which break at every NiceGUI/Quasar
    upgrade. Files still using Quasar selectors are ratcheted
    (LEGACY_E2E_Q_FILES); migrate them to ``tid()`` and remove them from
    the list.
    """
    return f'[data-testid="{name}"]'


def shot(locator, name: str) -> None:
    """Save a screenshot under $E2E_SHOTS (default /tmp/e2e-shots) — a
    portable, always-writable dir; locally you can point E2E_SHOTS at the
    session scratchpad. A screenshot failure must NEVER fail a test."""
    import os
    try:
        d = os.environ.get("E2E_SHOTS", "/tmp/e2e-shots")
        os.makedirs(d, exist_ok=True)
        locator.screenshot(path=os.path.join(d, name))
    except Exception as exc:  # noqa: BLE001 — diagnostic only
        print(f"  (screenshot {name} skipped: {exc})")


def check(label: str, got, expected=None) -> bool:
    """Assert and REPORT (never raise): prints PASS/FAIL, accumulates."""
    if expected is None:
        ok = bool(got)
        exp = "truthy"
    else:
        ok = got == expected
        exp = repr(expected)
    print(("PASS " if ok else "FAIL ") + f"{label}: {got!r}"
          + ("" if expected is None else f" (expected {exp})"))
    if not ok:
        FAILURES.append(label)
    return ok


def finish(browser, errors: list) -> None:
    """Print the verdict and exit non-zero on any failure/page error."""
    browser.close()
    if errors:
        FAILURES.extend(f"page error: {e}" for e in errors)
    if FAILURES:
        print(f"\nRESULT: FAIL ({len(FAILURES)} failed check(s))")
        for f in FAILURES:
            print(" -", f)
        sys.exit(1)
    print("\nRESULT: PASS")


def run(test_fn) -> None:
    """Boilerplate wrapper: sync_playwright + error collection + verdict.

    An exception inside the scenario is a FAILURE: the traceback prints
    FIRST, then the verdict says FAIL and the process exits non-zero. A
    crash must never leave a "RESULT: PASS" behind — the hand-written
    ``__main__`` blocks called finish() in a ``finally``, so the PASS
    printed BEFORE the traceback propagated (a grep on 'RESULT' turned
    a StopIteration into a false green in CI v8.6).

    Some scenarios need the page-error collector themselves
    (test_buttons inspects its list): the wrapper passes ``(page,
    errors)`` when the test function accepts it, else just ``page``.
    """
    errors: list[str] = []
    with sync_playwright() as p:
        browser, page = open_admin(p, errors)
        try:
            import inspect
            if len(inspect.signature(test_fn).parameters) >= 2:
                test_fn(page, errors)
            else:
                test_fn(page)
        except Exception as exc:  # noqa: BLE001 — the scenario crashed
            traceback.print_exc()
            FAILURES.append(f"unhandled exception: {exc!r}")
            finish(browser, errors)
            return
        finish(browser, errors)


def totp_code(secret: str) -> str:
    """The RFC 6238 code an authenticator displays right now (same
    parameters as the backend: SHA1, 6 digits, 30 s step). Inlined so
    the test does not need the backend package on the host."""
    import base64
    import hashlib
    import hmac
    import struct
    key = base64.b32decode(
        secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    counter = int(time.time()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter),
                      hashlib.sha1).digest()
    off = digest[-1] & 0xF
    value = (struct.unpack(">I", digest[off:off + 4])[0]
             & 0x7FFFFFFF) % 10 ** 6
    return str(value).zfill(6)
