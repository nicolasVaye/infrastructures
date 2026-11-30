"""Shared view building blocks used across the different content pages."""

from __future__ import annotations

from nicegui import ui

import ui_kit

from services.i18n import t
from services.tz import format_local


def _cancel_page_timers() -> None:
    """Stop the debug timers of the PREVIOUS page build (SPA navigation).

    ui.timer is NOT an element: sub_pages' clear() removes the old page's
    widgets but leaves its timers running forever in the same client —
    every visited page kept polling and the debug registry kept filling
    up (see UI_DEBUG banner). Timers created through debug_timer are
    registered per client and cancelled here at every new page build.
    """
    from nicegui import app
    for timer in app.storage.client.pop('debug_page_timers', []):
        timer.cancel()


def debug_timer(interval: float, callback, label: str,
                *, page_scoped: bool = True):
    """ui.timer that DECLARES itself to the per-page debug banner.

    page_scoped=True (default): the timer belongs to the CURRENT page —
    SPA navigation keeps ui.timers alive (they are not elements, sub_pages'
    clear() never cancels them), so it is registered for the NEXT page
    build to cancel (every visited page kept polling otherwise).

    page_scoped=False: per-CLIENT base machinery (heartbeat, identity
    watcher) that must survive sub-page navigations — shown in the banner
    but never cancelled by a page build.
    """
    from nicegui import app
    if page_scoped:
        registry = app.storage.client.setdefault('debug_timers', {})
        registry[label] = interval
        timer = ui.timer(interval, callback)
        app.storage.client.setdefault('debug_page_timers', []).append(timer)
        return timer
    persistent = app.storage.client.setdefault('debug_timers_persistent', {})
    persistent[label] = interval
    return ui.timer(interval, callback)


def _debug_banner() -> None:
    """UI_DEBUG=1: slim strip at the TOP of each page (not the header —
    the header is built once per browser load and never re-renders under
    SPA navigation, so a header strip accumulated every visited page's
    watchers and never moved). Rendered by page_header at every page
    build: it always shows the CURRENT page, resetting on navigation.

    The 1s refresher updates the chip LABELS in place (set_text): the
    previous full refreshable rebuild unmounted/re-mounted every Quasar
    portal on the page — all q-tooltips (table action buttons) closed and
    reopened each second: the "flickering tooltips" bug.
    """
    import os
    if os.environ.get('UI_DEBUG') != '1':
        return
    from nicegui import app

    # New page build: the previous page's watchers are not ours anymore
    # (per-CLIENT timers — heartbeat, identity watcher — are kept).
    _cancel_page_timers()
    app.storage.client['debug_timers'] = {}

    labels: dict = {}

    def _chip(key: str, cls: str, icon: str) -> None:
        with ui.element('span').classes(f'badge badge-{cls}') \
                .style('gap: 3px;') as span:
            ui_kit.icon(icon, size='0.7rem')
            labels[key] = ui.label('')
        labels[key + '_chip'] = span

    with ui.row().classes('w-full items-center gap-2 no-wrap flex-wrap').style(
            'font-family: monospace; font-size: 0.68rem; opacity: 0.85;'):
        _chip('sse', 'success', 'bolt')
        _chip('timers', 'info', 'timer')
        _chip('counters', 'default', 'data_usage')

    def _refresh() -> None:
        sse = app.storage.user.get('sse_status') or {}
        counters = {k: v for k, v in app.storage.user.items()
                    if k.endswith('_refresh_counter')}
        timers = {**(app.storage.client.get('debug_timers') or {}),
                  **(app.storage.client.get('debug_timers_persistent') or {})}
        connected = bool(sse.get('connected'))
        labels['sse'].set_text(
            f"seq={sse.get('last_seq', 0)} ev={sse.get('events', 0)} "
            f"rc={sse.get('connects', 0)}")
        labels['timers'].set_text(' | '.join(
            f"{k}@{v:g}s" for k, v in sorted(timers.items())))
        labels['counters'].set_text(' '.join(
            f"{k.replace('_refresh_counter', '')}={v}"
            for k, v in sorted(counters.items())))

    _refresh()
    # Plain ui.timer (NOT debug_timer): it must not be cancelled as a
    # "previous page watcher" — each page owns its own banner refresher,
    # and _cancel_page_timers only cancels registered debug timers.
    ui.timer(1.0, _refresh)


def page_header(title: str, subtitle: str | None = None) -> None:
    """Render a consistent page title, optional subtitle and a divider.

    Called at the top of every page/sub-page build: also resets the
    per-page debug context (UI_DEBUG=1 banner, see _debug_banner).
    (The admin-elevation gauge is NOT rendered here: it lives once per
    browser load in with_base_layout, glued under the header.)"""
    _debug_banner()
    with ui.column().classes('w-full gap-1 mt-0 mb-2'):
        ui.label(title).classes('page-title')
        if subtitle:
            ui.label(subtitle).classes('text-sm text-muted')
    ui.element('div').classes('divider mb-4')


def activity_sparkline(act: dict | None, display_tz) -> None:
    """24-bar activity sparkline: 10-minute buckets over the last 4 hours.

    ``act`` is one entry of GET /activity/users (Users tab, per user,
    cumulative across browsers) or /activity/sessions (Sessions tab, one
    browser/client per graph). ``None`` renders the neutral placeholder.
    """
    if act is None:
        ui.label('—').classes('text-xs text-muted')
        return
    bars = act.get('bars') or []
    total = sum(bars)
    peak = max(bars) if bars else 0
    last_at = act.get('last_activity')
    tip = t('activity.tooltip').format(
        n4h=total,
        n15=act.get('last15', 0),
        last=format_local(last_at, display_tz) if last_at else t('activity.none'),
    )
    with ui.element('div').style(
        'display: flex; align-items: flex-end; gap: 1px; '
        'height: 30px; width: 100px; cursor: default;'
    ).tooltip(tip):
        for count in bars:
            if count == 0:
                height, bg = 2, 'var(--border)'
            else:
                height = max(4, round(count / max(peak, 1) * 28))
                bg = 'var(--accent)'
            ui.element('div').style(
                f'width: 3px; height: {height}px; '
                f'background: {bg}; border-radius: 1px;'
            )


def safe_auto_refresh(fn):
    """Wrapper for timer-driven refreshes (auto-polling tables, boards…).

    After a logout — local or detected from another tab — the periodic
    timers may fire one last time with cleared/revoked credentials and raise
    an API 401. That is expected, not an error: swallow it instead of
    polluting the logs with tracebacks. Any other exception is re-raised.
    """
    from nicegui import app
    from shared.client.async_client import ApiError  # noqa: F401 — not re-exported by the package root

    def _safe() -> None:
        if not app.storage.user.get('authenticated', False):
            return
        try:
            fn()
        except ApiError as exc:
            if getattr(exc, 'status_code', None) != 401:
                raise
    return _safe



