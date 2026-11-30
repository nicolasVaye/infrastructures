"""Login page — authenticates against the backend REST API.

Credentials are verified by the backend (single source of truth for users,
roles and sessions); the frontend stores the returned JWTs in its session
storage and shows the account dropdown / pages based on the /auth/me payload.
"""

import json
import logging
import time
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Request  # noqa: F401  (injected by NiceGUI into page handlers)
from nicegui import app, ui

import ui_kit

from core.security import is_locked, record_attempt
from services import api_client
from services.api_client import AuthenticationError
from components.notifications import notify
from services.i18n import (LANGUAGES, apply_stored_language, current_language, set_language, t)

logger = logging.getLogger(__name__)

# CSS cached once at import so it is not read from disk per request
_CSS = (Path(__file__).parent.parent / 'assets' / 'css' / 'global-css.css').read_text()


def get_current_year() -> int:
    return time.localtime().tm_year


@ui.page('/login')
async def login_page(request: Request, redirect_to: str = '/', reason: str = '') -> None:
    """Login page — posts credentials to POST /auth/login on the backend."""

    # Prevent open redirect
    if not redirect_to.startswith('/') or redirect_to.startswith('//'):
        redirect_to = '/'

    if reason not in ('timeout', 'expired', 'revoked'):
        reason = ''

    if app.storage.user.get('authenticated', False):
        ui.navigate.to(redirect_to)
        return

    # Language of the ANONYMOUS login page: ?lang=xx wins, then the
    # browser's Accept-Language, then the stored/default language. We only
    # reach this point when NOT authenticated, so a stored language can
    # only be stale (previous session) — Accept-Language must win over it.
    # Once logged in, the account's own language takes over (try_login).
    q_lang = request.query_params.get('lang', '')
    if q_lang in LANGUAGES:
        set_language(q_lang)
    else:
        for part in request.headers.get('Accept-Language', '').split(','):
            code = part.split(';')[0].strip().lower()
            for cand in (code, code[:2]):
                if cand in LANGUAGES:
                    set_language(cand)
                    break
            else:
                continue
            break

    # Client-side fallback: some browsers (Firefox + service worker, or a
    # navigator.language that diverges from the Accept-Language the server
    # saw) end up with a wrong server-side guess. If no explicit ?lang= is
    # present and navigator.language says otherwise, reload ONCE with the
    # explicit param (the guard prevents any redirect loop).
    ui.add_head_html(
        '<script>(function(){'
        'var q=new URLSearchParams(location.search);'
        'if(q.get("lang"))return;'
        'var cur=' + json.dumps(current_language()) + ';'
        'var nav=(navigator.language||"").toLowerCase();'
        'var sup=' + json.dumps(list(LANGUAGES)) + ';'
        'var cand=sup.indexOf(nav)>=0?nav:(sup.indexOf(nav.slice(0,2))>=0?nav.slice(0,2):null);'
        'if(cand&&cand!==cur){q.set("lang",cand);location.replace("/login?"+q.toString());}'
        '})();</script>')

    # Capture IP at page-load time (HTTP context), not in the click handler
    forwarded_for = request.headers.get('X-Forwarded-For', '')
    client_ip: str = forwarded_for.split(',')[0].strip() if forwarded_for else (
        request.client.host if request.client else 'unknown'
    )
    # The browser's real User-Agent (this page request comes straight from
    # the browser, not through httpx2) — forwarded to the backend so the
    # session record shows 'Chrome · Windows' instead of 'python-httpx2'.
    browser_ua: str = request.headers.get('User-Agent', '')

    async def try_login() -> None:
        if not username.value or not password.value:
            notify(t('login.enter_credentials'), type='warning')
            return

        # Rate-limit by IP and by targeted username so neither a single source
        # nor a single account can be brute-forced from the login page itself.
        user_key = f"user:{username.value.strip().lower()}"
        for key in (client_ip, user_key):
            locked, lock_msg = is_locked(key)
            if locked:
                notify(lock_msg, type='negative')
                return

        try:
            user = await api_client.login(username.value.strip(), password.value,
                                          user_agent=browser_ua or None)
        except AuthenticationError as exc:
            record_attempt(client_ip, success=False)
            record_attempt(user_key, success=False)
            logger.warning(f"Failed login for '{username.value}' from {client_ip}")
            # The backend already recorded the failure in its audit trail.
            notify(exc.message, type='negative')
            return

        record_attempt(client_ip, success=True)
        record_attempt(user_key, success=True)
        logger.info(f"Login successful for '{user['username']}' from {client_ip}")
        now_ts = time.time()
        app.storage.user.update({
            'authenticated': True,
            'email': user.get('email'),
            'display_name': user.get('display_name'),
            # Flag + version only (never the image bytes in the cookie):
            # the header renders GET /avatar?v=N from these.
            'has_avatar': bool(user.get('has_avatar')),
            'avatar_version': int(user.get('avatar_version') or 0),
            'login_at': now_ts,
            'last_activity': now_ts,
        })
        # The account's own language takes over from the ?lang= choice
        apply_stored_language()
        # Kick off the first heartbeat so the user shows up as connected
        await api_client.heartbeat()
        ui.navigate.to('/change-password' if user['must_change_password'] else redirect_to)

    # Styling
    from services import theme as theme_service
    theme_service.apply(theme_service.current())

    # Full-screen datacenter background behind the login card.
    # (A fixed, non-interactive overlay div: works regardless of how the
    # page body is styled by the theme.)
    ui.html(
        '<div style="position:fixed;inset:0;z-index:-1;'
        'background-image:url(\'/assets/images/login_bg.svg\');'
        'background-size:cover;background-position:center;'
        'background-color:#eef1f8;"></div>',
        sanitize=False,
    )
    ui.add_head_html(f'<style>{_CSS}</style>')
    ui.add_head_html('<link rel="stylesheet" href="/assets/css/icons.css">')
    ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1.0">')

    # Notice for logouts detected client-side (logout/revocation in another
    # tab). The redirect deliberately goes to a CLEAN '/login' URL — a query
    # parameter there broke signing back in — so the banner is rendered
    # client-side from the localStorage breadcrumb instead. The tab that
    # initiated the logout recognises its own nonce (sessionStorage) and
    # sees no banner.
    ui.add_head_html('<script>window.__LOGIN_BANNER_TEXT = '
                     + json.dumps(t('login.msg_revoked')) + ';</script>')
    ui.add_head_html('''<script>
(function () {
  var t = localStorage.getItem('infra-logout-at');
  var self = sessionStorage.getItem('infra-logout-self');
  if (t && (Date.now() - Number(t)) < 60000 && t !== self) {
    localStorage.removeItem('infra-logout-at');
    function show() {
      var d = document.createElement('div');
      d.textContent = window.__LOGIN_BANNER_TEXT;
      d.style.cssText = 'position:fixed;top:18px;left:50%;transform:translateX(-50%);'
        + 'z-index:9999;background:#f59e0b;color:#fff;padding:10px 20px;border-radius:8px;'
        + 'font-family:sans-serif;font-size:14px;box-shadow:0 2px 10px rgba(0,0,0,.25);'
        + 'max-width:90%;text-align:center;';
      document.body.appendChild(d);
      setTimeout(function () { d.remove(); }, 7000);
    }
    if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', show); }
    else { show(); }
  }
})();
</script>''')

    if reason:
        _msg = (
            t('login.msg_timeout')
            if reason == 'timeout'
            else t('login.msg_revoked')
            if reason == 'revoked'
            else t('login.msg_expired')
        )
        ui.timer(0.5, lambda m=_msg: notify(m, type='warning', duration=7000), once=True)

    def _switch_lang(e) -> None:
        q = {'lang': e.value}
        if redirect_to != '/':
            q['redirect_to'] = redirect_to
        if reason:
            q['reason'] = reason
        ui.navigate.to('/login?' + urlencode(q))

    with ui.row().classes('absolute top-0 right-0 q-pa-md').style('z-index:10;'):
        ui_kit.select(LANGUAGES, value=current_language(), on_change=_switch_lang) \
            .props('dense outlined options-dense') \
            .classes('login-lang-select') \
            .style('min-width:140px;background:rgba(255,255,255,.9);'
                   'border-radius:6px;')

    with ui.column().classes('absolute-center items-center gap-2').style(
        'min-height: 70vh; width: 100%; padding: 1rem;'
    ):
        # Logo
        ui.html(
            '<div style="width:15rem;height:7rem;'
            'background-image:url(\'/logo\');'
            'background-size:contain;background-repeat:no-repeat;'
            'background-position:center;margin-bottom:1rem;"></div>',
            sanitize=False,
        )

        with ui_kit.card().classes('login-card').style('width: 100%; max-width: 450px;'):
            with ui.column().classes('w-full gap-4'):
                ui.label(t('login.title')).classes('text-xl font-bold text-center mb-2')

                with ui.column().classes('w-full gap-3'):
                    with ui.element('div').classes('w-full'):
                        ui.label(t('login.username')).classes('field-label')
                        username = ui_kit.input(placeholder='').classes('w-full').props('outlined dense')
                        username.on('keydown.enter', try_login)

                    with ui.element('div').classes('w-full'):
                        ui.label(t('login.password')).classes('field-label')
                        password = ui_kit.input(
                            password=True, password_toggle_button=True
                        ).classes('w-full').props('outlined dense')
                        password.on('keydown.enter', try_login)

                    ui_kit.button(t('login.sign_in'), on_click=try_login, color='white') \
                        .props('no-caps') \
                        .classes('button button-primary w-full mt-4')

                # External OIDC providers (e.g. Keycloak), managed by admins.
                try:
                    import httpx2 as _httpx
                    _providers = (await _httpx.AsyncClient(timeout=5.0).get(
                        f"{api_client.BACKEND_URL}/auth/providers")).json()
                except Exception:  # noqa: BLE001 — login must work if the API hiccups
                    _providers = []
                if _providers:
                    ui.separator().classes('my-2')
                    ui.label(t('login.or_sign_in_with')).classes('text-xs text-muted w-full text-center')
                    for _p in _providers:
                        async def _oidc_login(idp_id: int = _p['id']) -> None:
                            import httpx2 as _h
                            try:
                                async with _h.AsyncClient(base_url=api_client.BACKEND_URL, timeout=10.0) as c:
                                    r = await c.get(f'/auth/oidc/{idp_id}/authorize')
                                r.raise_for_status()
                                data = r.json()
                            except Exception as exc:  # noqa: BLE001
                                notify(str(exc), type='negative')
                                return
                            # The state is signed by the backend; the callback
                            # page sends it back for verification.
                            app.storage.user['oidc_state'] = data['state']
                            ui.navigate.to(data['authorize_url'], new_tab=False)

                        ui_kit.button(t('login.oidc_sign_in').format(name=_p['name']), icon='key',
                                  on_click=_oidc_login, color='white') \
                            .props('no-caps outline') \
                            .classes('button w-full mt-2')

        ui.label(t('login.copyright').format(year=get_current_year())) \
            .classes('text-xs text-muted mt-6')
