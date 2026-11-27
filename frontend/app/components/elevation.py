"""Time-limited admin elevation (2FA): countdown gauge + TOTP code dialog.

When an admin account has TOTP 2FA enabled (see /account), the backend
answers 403 "Elevation required" to every admin-only endpoint until the
CALLING session presents a valid code (POST /auth/elevate). The
super-power then lasts elevation_ttl_minutes (default 30) and this
module materializes it:

- a GAUGE in the BACKGROUND of the header account button (top right):
  a semi-transparent gradient — amber at 100% while the admin actions
  are locked, green shrinking with the minutes left once elevated.
  The button registers itself through attach_button_gauge() (called by
  header.account_widget on every render); install() (called once per
  browser load by with_base_layout) primes the registry and the poll;
- an UNLOCK ENTRY in the account dropdown menu ("Débloquer les actions
  admin" — greyed out while 2FA is off, clickable once enabled);
- a code DIALOG created once per client (ensure_dialog, called by
  with_base_layout — stable context, survives SPA navigations) that the
  menu entry AND every 403 handler open.

Everything updates IN PLACE (element.style): the gauge repaints through
a layout-scoped 10 s debug_timer poll of GET /auth/elevation — never a
refreshable, which would flicker the tooltips (v7.55 rule).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from nicegui import context, ui

logger = logging.getLogger(__name__)

# Semi-transparent gauge colors, painted as the account button's own
# background (linear-gradient from the left).
_GREEN_GAUGE = 'rgba(34,197,94,0.35)'    # elevated: shrinks with time left
_AMBER_GAUGE = 'rgba(245,158,11,0.45)'    # locked: full-width amber

# Per-client registries (element refs must NOT go through
# app.storage.client — the JSON serializer would eat them).
_dialogs: dict = {}   # client.id -> EditDialog
_codes: dict = {}     # client.id -> the dialog's code input control
_gauges: dict = {}    # client.id -> {'btn': account button, 'state': last API
                      # state, 'menu_label': dropdown entry label element}


def _is_admin() -> bool:
    from nicegui import app
    return (app.storage.user.get('authenticated', False)
            and app.storage.user.get('role') == 'admin')


def fetch_state() -> dict | None:
    """GET /auth/elevation for the calling session; None when the user
    is not authenticated or the call failed (the heartbeat will sort
    the 401s out — never raise from a render path)."""
    from nicegui import app
    if not app.storage.user.get('authenticated', False):
        return None
    try:
        from core.database import get_session
        with get_session() as api:
            return api.get('/auth/elevation')
    except Exception:
        return None


def ensure_dialog() -> None:
    """Create the elevation dialog once per client (base layout build)."""
    try:
        cid = context.client.id
    except Exception:
        return
    if cid in _dialogs or not _is_admin():
        return
    from components.edit_dialog import EditDialog
    from services.i18n import t
    dlg = EditDialog(t('elevate.title'), description=t('elevate.desc'))
    code = dlg.text(t('twofa.code'), required=True)

    def _submit() -> None:
        from components.notifications import notify
        from core.database import get_session
        from services.i18n import t
        try:
            with get_session() as api:
                api.post('/auth/elevate', json={'code': code.value})
        except Exception as exc:
            detail = str(getattr(exc, 'detail', None) or exc)
            # A malformed code is rejected by the API's 422 format
            # validation BEFORE the TOTP check runs (detail = the raw
            # pydantic error list) — map both cases to the localized
            # toast, never show the raw validation error.
            bad_code = ('Invalid code' in detail
                        or getattr(exc, 'status_code', None) == 422)
            notify(t('elevate.invalid') if bad_code else detail,
                   type='negative')
            return
        notify(t('elevate.done'), type='positive')
        dlg.close()
        code.set_value('')
        # Repaint the gauge immediately; refresh() also re-renders the
        # header account widget on the elevated flip (the dropdown entry
        # then shows the remaining minutes).
        refresh()

    dlg.track(code)
    dlg.footer(_submit, save_label=t('elevate.button'))
    # The code field must always be EMPTY when the dialog opens. Clear it
    # on 'show' — the dialog content is (re-)created at that moment, so a
    # set_value() while the dialog is closed would be lost (observed: the
    # last valid code lingered in the field on reopen).
    dlg.on_show(lambda: code.set_value(''))
    _dialogs[cid] = dlg
    _codes[cid] = code


def open_dialog() -> None:
    """Open the elevation dialog of the current client (dropdown entry,
    403 handler) — but ONLY while the admin actions are actually locked:
    a live elevation must never pop the dialog again. The code field is
    always cleared on open (a previous attempt, valid or not, must not
    linger in it)."""
    try:
        cid = context.client.id
    except Exception:  # threadpool context without a client
        return
    state = fetch_state() or {}
    if state.get('enabled') and state.get('elevated'):
        return   # already unlocked for this session: no popup
    code = _codes.get(cid)
    if code is not None:
        code.set_value('')
    dlg = _dialogs.get(cid)
    if dlg is not None:
        dlg.open()


def is_elevation_error(detail) -> bool:
    """True when an API error detail is the backend's stable
    'Elevation required' marker (used by error handlers to open the
    dialog instead of showing a raw English toast)."""
    return 'Elevation required' in str(detail or '')


def is_2fa_required_error(detail) -> bool:
    """True when an API error detail is the backend's stable
    'Two-factor required' marker (mandatory 2FA deployment, admin account
    without 2FA yet: sensitive writes are locked until 2FA is set up —
    there is no code to enter, so NO dialog, just guidance)."""
    return 'Two-factor required' in str(detail or '')


def handle_write_error(exc) -> bool:
    """Call at the TOP of admin write handlers' `except` blocks: when the
    backend answered 403 'Two-factor required' (mandatory 2FA, account
    not enrolled yet) show a localized guidance toast; when it answered
    403 'Elevation required' (the 2FA 'sudo' gate on sensitive writes),
    show the localized notice and open the elevation dialog instead of a
    raw error popup. Returns True when handled."""
    detail = str(getattr(exc, 'detail', None) or exc)
    from components.notifications import notify
    from services.i18n import t
    if is_2fa_required_error(detail):
        notify(t('elevate.need2fa'), type='warning', title=t('elevate.title'))
        return True
    if not is_elevation_error(detail):
        return False
    notify(t('elevate.required'), type='warning', title=t('elevate.title'))
    open_dialog()
    return True


def remaining_minutes(state: dict) -> float:
    until = state.get('elevated_until')
    if not until:
        return 0.0
    until_dt = datetime.fromisoformat(str(until).replace('Z', '+00:00'))
    return (until_dt - datetime.now(timezone.utc)).total_seconds() / 60


def _paint(state: dict) -> None:
    """Repaint the header account button's gauge from the API state:
    amber at 100% while the admin actions are locked, green shrinking
    with the remaining minutes once elevated. The gauge is a
    semi-transparent linear-gradient painted as the button's OWN
    background — inline !important, because the .header-account-btn CSS
    sets `background` with !important too (and the :hover rule would
    otherwise reset the image)."""
    try:
        cid = context.client.id
    except Exception:
        return
    gauge = _gauges.get(cid)
    if gauge is None:
        return
    gauge['state'] = state
    btn = gauge.get('btn')
    if btn is None:
        return
    if not state:
        btn.style('background-image:none !important;')
        return
    if not state.get('enabled'):
        # 2FA off: full amber when the deployment MANDATES 2FA (actions
        # locked until the admin enrolls), no gauge in legacy mode.
        if state.get('required'):
            btn.style('background-image:linear-gradient(90deg, '
                      f'{_AMBER_GAUGE} 100%, transparent 100%) !important;')
        else:
            btn.style('background-image:none !important;')
        return
    ttl = max(state.get('ttl_minutes', 30), 1)
    left = remaining_minutes(state)
    if left > 0:
        frac = max(0.0, min(1.0, left / ttl))
        color = _GREEN_GAUGE
    else:
        frac = 1.0
        color = _AMBER_GAUGE
    pct = frac * 100
    btn.style('background-image:linear-gradient(90deg, '
              f'{color} {pct:.1f}%, transparent {pct:.1f}%) '
              '!important;')


def t_left(left: float) -> str:
    from services.i18n import t
    return t('elevate.left').format(n=max(1, round(left)))


def t_expired() -> str:
    from services.i18n import t
    return t('elevate.expired')


def refresh() -> None:
    """Poll /auth/elevation NOW, repaint the gauge, and re-render the
    header account widget when the enabled/elevated flags FLIP (the
    dropdown's unlock entry is rendered there: greyed while 2FA is off,
    countdown while elevated — it must not go stale when 2FA is
    enabled/disabled or the elevation expires). Called by the 10 s
    layout poll AND directly after 2FA enable/disable / elevation."""
    try:
        cid = context.client.id
    except Exception:
        return
    prev = (_gauges.get(cid) or {}).get('state') or {}
    state = fetch_state() or {}
    _paint(state)
    _paint_menu_label(state)
    if (bool(prev.get('enabled')), bool(prev.get('elevated'))) != (
            bool(state.get('enabled')), bool(state.get('elevated'))):
        from nicegui import app
        header_refresh = app.storage.client.get('header_account_refresh')
        if header_refresh is not None:
            header_refresh()


def _menu_text(state: dict) -> str:
    from services.i18n import t
    if state.get('enabled') and state.get('elevated'):
        return t_left(remaining_minutes(state))
    if not state.get('enabled') and state.get('required'):
        return t('elevate.enable2fa')
    return t('elevate.open')


def _paint_menu_label(state: dict) -> None:
    """Recompute the dropdown entry's label (countdown while elevated,
    'unlock' label otherwise) so it is never stale."""
    try:
        cid = context.client.id
    except Exception:
        return
    gauge = _gauges.get(cid)
    lbl = gauge and gauge.get('menu_label')
    if lbl is not None:
        lbl.set_text(_menu_text(state))


def attach_menu_label(lbl) -> None:
    """Register the dropdown entry's label element (called by
    header.account_widget on every render) so refresh() can recompute
    its text on each poll and when the dropdown opens."""
    if not _is_admin():
        return
    try:
        cid = context.client.id
    except Exception:
        return
    gauge = _gauges.setdefault(cid, {'btn': None, 'state': None})
    gauge['menu_label'] = lbl
    _paint_menu_label(gauge.get('state') or {})


def install() -> None:
    """Prime the per-client registry and start the layout-scoped 10 s
    poll of GET /auth/elevation (called ONCE per browser load by
    with_base_layout, next to ensure_dialog). Creates NO DOM of its
    own: the gauge surface is the header account button, registered by
    header.account_widget through attach_button_gauge()."""
    if not _is_admin():
        return
    try:
        cid = context.client.id
    except Exception:
        return
    _gauges.setdefault(cid, {'btn': None, 'state': None})
    _paint(fetch_state() or {})
    from views._common import debug_timer
    debug_timer(10.0, refresh, 'elevation-watch', page_scoped=False)


def attach_button_gauge(btn) -> None:
    """Register the header account button as this client's gauge surface
    and paint it from the last known state. Called on EVERY
    account_widget render — the refreshable recreates the button
    element, so the ref must be re-registered each time."""
    if not _is_admin():
        return
    try:
        cid = context.client.id
    except Exception:
        return
    gauge = _gauges.setdefault(cid, {'btn': None, 'state': None})
    gauge['btn'] = btn
    _paint(gauge.get('state') or fetch_state() or {})
