"""DCIM page — sites, rooms, racks, devices, model catalog and documents.

One hub page (/dcim) with lazy tabs, mirroring the App Settings hub pattern:
each tab body is built on first activation, refetches on the DCIM SSE counter
(``dcim_changed`` events, bumped by events_client) and falls back to a 30s poll.

Business rules surfaced here:
- ownership (operator vs tenant/colocation) is visible and editable;
- rack elevation visual (U map) from GET /dcim/racks/{id}/occupancy;
- placements/overlaps are validated by the backend (409/422 shown as toasts);
- writes are admin-only: the buttons are hidden for non-admins and the
  backend re-checks anyway. The role is injected per row (`isAdmin`) for the
  Quasar action-cell slots.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
from pathlib import Path

from nicegui import app, ui

import ui_kit

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.notifications import dismiss_toast, notify, notify_ongoing
from core.database import get_session
from models.enums import UserRole
from services.i18n import t
from views._common import page_header, safe_auto_refresh

# v7.97 split step 2: the section builders live in views/dcim/*, the
# shared API/UI helpers in views/dcim/common.py (single import point).
from views.dcim import (common as dcim_common,  # noqa: F401
                        devices as dcim_devices, models as dcim_models,
                        rack_view as dcim_rack_view,
                        sites as dcim_sites,
                        stock_cards as dcim_stock_cards)
from views.dcim.common import (  # noqa: F401
    POLL_SECONDS, _MOVE_TOAST_ID, _SECTION_TITLES,
    _act, _api_error_toast, _bump_fetch_epoch, _badge, _call, _fetch,
    _fetch_cached, _is_admin, _owner_cell,  _write,
)

# Fallback poll: SSE normally refreshes instantly, but a stalled stream
# (backend restart, network hiccup) must not leave a stale table on screen.
from views.dcim_assets import (  # noqa: F401 — module split (v7.96)
    _ACTIONS_SLOT,
    _ARROWS_ONLY,
    _CATEGORIES,
    _CIRCLE_PX,
    _CLICK_PX,
    _CLUSTER_PX,
    _DCIM_TABLE_STYLE,
    _GEOCODE_CACHE,
    _ICON_ROOM,
    _ICON_ROOM_MOVE,
    _ICON_SITE,
    _ICON_SITE_MOVE,
    _LIB_DIR,
    _MOVE_ARROWS,
    _MOVE_GLOBE,
    _MOVE_HOME,
    _PLAN_JS,
    _RACK_STATUS_COLORS,
    _ROOM_FAN_RADIUS_PX,
    _ROOM_FAN_ZOOM,
    _ROOM_LABEL_ICON,
    _ROOM_MOVING,
    _ROOM_PIN,
    _SITE_LABEL_ICON,
    _SITE_MOVING,
    _SITE_PIN,
    _TREE_ACTIONS_SLOT,
    _cluster_layout,
    _dist_m,
    _div_icon,
    _fan_stacked_rooms,
    _geocode,
    _geocode_hit,
    _icon_for,
    _keep_scroll,
    _lib_cache,
    _lib_match,
    _lib_url,
    _library,
    _mercator_px,
    _reverse_geocode,
    _search_marker,
    _zoom_for_hit,
)

def content(page: str = 'overview') -> None:
    """One sub-page per DCIM section (nav-bar sub-menu); /dcim itself is
    the overview only — the former tabs are standalone pages reachable
    from the Datacenters branch in the sidebar."""
    ui.add_head_html(_DCIM_TABLE_STYLE)
    page_header(t(_SECTION_TITLES.get(page, 'dcim.title')), t('dcim.subtitle'))

    # Lookup lists cached for the dialogs; refreshed with the KPI strip.
    cache: dict = {'sites': [], 'rooms': [], 'rack_models': [], 'device_models': []}
    admin = _is_admin()

    state = {
        'tab': page,
        'site': None,                 # selected site (sites tab)
        'filter_site': None, 'filter_room': None,
        'search_device': '', 'filter_status': None, 'filter_owner': None,
        'device_sort': [],            # multi-sort levels: [{'by': field, 'desc': bool}]
        'seen_counter': app.storage.user.get('dcim_refresh_counter', 0),
        'collapsed_sites': set(),   # tree table: sites whose rooms are folded
        'selected_rack': None,     # 2D room plan: rack selected in plan mode
        'middle_mode': 'map',      # sites page middle pane: 'map' | 'plan'
        'tree_collapsed': set(),    # racks tree: folded 'site-{id}'/'room-{id}' keys
        'plan_zoom': 1.0,           # 2D room plan: 1.0 = fit, 0.5..4.0
    }
    refreshers: dict = {}

    # Stable container for the dialogs opened from table rows: those rows
    # live inside @ui.refreshable containers, and a refresh (30s poll, SSE
    # event) CLEARS the container — killing any dialog that was created in
    # the row's click context. Every dialog is moved here (see _anchor and
    # EditDialog) so refreshes never close a popup again.
    app.storage.client['dialog_anchor'] = ui.column().classes('w-full')

    from contextlib import contextmanager as _cm

    @_cm
    def _dialog_scope():
        """Create dialogs INSIDE the stable anchor: NiceGUI's Dialog ties
        a weakref canary to its CREATION context — a table refresh GCs the
        canary and self-deletes the dialog (even after move()). Created in
        the anchor, both canary and dialog survive the refreshes."""
        container = app.storage.client.get('dialog_anchor')
        if container is not None:
            with container:
                yield
        else:
            yield

    # v8.0 perf pass: the four lookup lists are loaded LAZILY, per page.
    # models needs neither sites nor rooms; devices needs no rack models —
    # loading all four everywhere was half of every page's REST chatter.
    # The dialog-shared lists still live in cache[...] but every fetch
    # goes through _fetch_cached (dedup within the refresh cycle).
    _PAGE_CACHE_KEYS = {
        'overview': ('sites', 'rooms'),
        'sites': ('sites', 'rooms'),
        'racks': ('sites', 'rooms', 'rack_models'),
        # devices reads brand/model/category denormalized on each DeviceOut
        # row; the model catalog is fetched lazily by the add/edit dialog.
        'devices': (),
        'models': ('rack_models', 'device_models'),
    }
    _CACHE_PATHS = {'sites': '/dcim/sites', 'rooms': '/dcim/rooms',
                    'rack_models': '/dcim/rack-models',
                    'device_models': '/dcim/device-models'}

    def _load_cache() -> None:
        for key in _PAGE_CACHE_KEYS.get(page, ('sites', 'rooms')):
            cache[key] = _fetch_cached(cache, _CACHE_PATHS[key])

    def _site_label(site_id) -> str:
        s = next((x for x in cache['sites'] if x['id'] == site_id), None)
        return s['name'] if s else '?'

    # v7.97 split: the rack view and the rack dialogs live in
    # views/dcim/rack_view.py; their injected dependencies (scope, admin,
    # cache...) are bound ONCE here — the dicts mutate in place, so the
    # partials stay valid for the whole page.
    import functools as _ft

    _rack_visual = _ft.partial(dcim_rack_view.rack_visual, _dialog_scope,
                               dcim_rack_view._rack_dialog, admin, cache,
                               state=state)
    # v8.x 'equip' mode: the SAME rack view rendered INLINE in the /dcim/sites
    # middle pane (pane=True) when a rack row is selected — no dialog.
    _rack_equip = _ft.partial(dcim_rack_view.rack_visual, None, None,
                              admin, cache, pane=True, state=state)
    # CSS + delegated DnD JS of the rack view, injected ONCE per page build
    # (the equip pane refreshes on every SSE — assets must not accumulate).
    dcim_rack_view.inject_rack_view_assets()
    # v8.x: the stock-cards DnD assets (row cursors, drag highlight) are
    # shared by the /dcim/sites panes AND the overview rack dialog
    dcim_stock_cards.inject_stock_cards_assets()
    _add_rack_partial = _ft.partial(dcim_rack_view._add_rack_dialog,
                                     _site_label, cache, state)

    # ---------------------------------------------------------------- KPIs --
    @ui.refreshable
    def kpis() -> None:
        sites = cache['sites'] or []
        rooms = cache['rooms'] or []
        racks = _fetch_cached(cache, '/dcim/racks')
        devices = _fetch_cached(cache, '/dcim/devices')

        used_u = 0
        total_u = sum(r.get('u_size') or 0 for r in racks)
        racked = stock = tenant_devices = 0
        for d in devices:
            if d.get('rack_id') and d.get('rack_position_start'):
                racked += 1
                used_u += d.get('height_u') or 1
            elif d.get('status') == 'stock':
                stock += 1
            if d.get('owner_type') == 'tenant':
                tenant_devices += 1
        free_u = max(0, total_u - used_u)

        def _stat(icon, label, value, hint='', color='var(--accent)'):
            with ui.element('div').style(
                    'flex:1;min-width:150px;padding:16px 22px;'
                    'border-right:1px solid var(--border)'):
                with ui.row().classes('items-center gap-2 mb-1'):
                    ui_kit.icon(icon).style(f'font-size:1rem;color:{color}')
                    ui.label(label).classes('label-text')
                ui.label(str(value)).classes('text-2xl font-bold')
                if hint:
                    ui.label(hint).classes('text-xs text-muted mt-1')

        with ui.row().classes('gap-0 flex-wrap mb-4 w-full').style(
                'border:1px solid var(--border);border-radius:var(--radius-lg);overflow:hidden'):
            _stat('location_on', t('dcim.kpi.sites'), len(sites))
            _stat('meeting_room', t('dcim.kpi.rooms'), len(rooms))
            _stat('view_column', t('dcim.kpi.racks'), len(racks),
                  hint=t('dcim.kpi.free_u').format(u=free_u))
            _stat('dns', t('dcim.kpi.devices_racked'), racked,
                  hint=t('dcim.kpi.used_u').format(u=used_u))
            _stat('inventory_2', t('dcim.kpi.devices_stock'), stock, color='#71717a')
            _stat('group', t('dcim.kpi.tenant_devices'), tenant_devices, color='#60a5fa')

    def _refresh_all() -> None:
        _load_cache()
        if page == 'overview':
            kpis.refresh()
        ref = refreshers.get(state['tab'])
        if ref is not None:
            ref()

    def _watch_sse() -> None:
        counter = app.storage.user.get('dcim_refresh_counter', 0)
        if counter != state['seen_counter']:
            state['seen_counter'] = counter
            # Someone changed something (maybe ANOTHER browser): whatever
            # the TTL cache holds is stale now, the refetch below must
            # go to the wire.
            _bump_fetch_epoch()
            _refresh_all()

    def _poll_refresh() -> None:
        # v8.0 perf pass: the poll is a FALLBACK for a stalled SSE
        # stream, not a second live channel — when the stream is healthy
        # the SSE counter already carries every change (the events_client
        # watchdog flips 'connected' to False after 25 s of silence and
        # the poll resumes).
        sse = app.storage.user.get('sse_status') or {}
        if sse.get('connected'):
            return
        _refresh_all()

    if app.storage.user.get('authenticated', False):
        from views._common import debug_timer
        debug_timer(0.5, safe_auto_refresh(_watch_sse), f'dcim-sse[{page}]')
        debug_timer(POLL_SECONDS, safe_auto_refresh(_poll_refresh),
                    f'dcim-poll[{page}]')

    # --------------------------------------------------------------- dialogs -
    async def _delete_guarded_flow(kind: str, obj: dict,
                                   precheck: tuple[str, str] | None = None
                                   ) -> bool:
        """SHARED DCIM delete flow: optional occupancy pre-check (clear
        toast, no pointless confirm dialog) → confirm → DELETE → toast.
        Returns True when the object was actually deleted. ``kind``
        drives everything — the i18n keys
        dcim.{kind}.delete_blocked/delete_confirm/deleted and the REST
        path /dcim/{kind}s/{id} — so racks and rooms (and future kinds)
        cannot drift apart. ``precheck`` = (fetch_path, param_name) of
        the children that block the deletion (the backend enforces 409
        anyway: this is UX, not the integrity guarantee)."""
        if precheck:
            path, pname = precheck
            inside = _fetch(path, params={pname: obj['id']})
            if inside:
                notify(t(f'dcim.{kind}.delete_blocked')
                       .format(n=len(inside)), type='warning')
                return False
        with _dialog_scope():
            ok = await confirm_dialog(
                t(f'dcim.{kind}.delete_confirm').format(name=obj['name']),
                title=t('dcim.delete'), danger=True)
        if not ok:
            return False
        if _call('delete', f"/dcim/{kind}s/{obj['id']}"):
            from views.dcim.undo import push_restore
            push_restore(kind, obj['id'])  # soft delete: undo = restore
            notify(t(f'dcim.{kind}.deleted'), type='positive')
            return True
        return False

    async def _delete_room_flow(room: dict) -> None:
        """Delete a room (sites tree action and property panel share this
        flow) — a room that still contains racks is refused upfront."""
        await _delete_guarded_flow('room', room,
                                   precheck=('/dcim/racks', 'room_id'))

    def _attachments_dialog(entity_type: str, entity_id: int, label: str) -> None:
        with _dialog_scope(), ui_kit.dialog() as dialog, ui.column().classes('login-card gap-3') \
                .style('min-width:480px;max-width:580px'):
            ui.label(t('dcim.files.title').format(label=label)).classes('section-title')

            @ui.refreshable
            def files() -> None:
                items = _fetch('/dcim/attachments',
                               params={'entity_type': entity_type, 'entity_id': entity_id})
                if not items:
                    ui.label(t('dcim.files.empty')).classes('text-sm text-muted')
                for a in items:
                    with ui.row().classes('items-center gap-2 w-full justify-between'):
                        with ui.row().classes('items-center gap-2'):
                            icon = {'quote': 'request_quote', 'po': 'shopping_cart',
                                    'maintenance': 'build', 'invoice': 'receipt'} \
                                .get(a['kind'], 'description')
                            ui_kit.icon(icon, size='1rem').classes('text-muted')
                            ui.label(a['filename']).classes('text-sm')
                            _badge(a['kind'], 'badge-info')
                        with ui.row().classes('items-center gap-0'):
                            ui_kit.button(icon='download',
                                      on_click=lambda _, aid=a['id']:
                                      ui.download(f'/dcim-attachment/{aid}')) \
                                .props('flat dense round').tooltip(t('dcim.files.download'))
                            if admin:
                                async def _rm(aid=a['id']):
                                    if await confirm_dialog(t('dcim.files.delete_confirm'),
                                                            title=t('dcim.delete'),
                                                            danger=True):
                                        if _call('delete', f'/dcim/attachments/{aid}'):
                                            files.refresh()
                                ui_kit.button(icon='delete', color='negative',
                                          on_click=_rm).props('flat dense round')

            files()

            if admin:
                ui.element('div').classes('divider my-2')
                ui.label(t('dcim.files.upload')).classes('text-sm text-muted')
                kind = ui_kit.select(
                    {'quote': t('dcim.files.kind.quote'), 'po': t('dcim.files.kind.po'),
                     'maintenance': t('dcim.files.kind.maintenance'),
                     'invoice': t('dcim.files.kind.invoice')},
                    value='quote', label=t('dcim.files.col.kind'))

                async def _upload(e):
                    raw = e.content.read if callable(e.content) else e.content
                    if not isinstance(raw, (bytes, bytearray)):
                        raw = bytes(raw or b'')
                    if _call('post', '/dcim/attachments', json={
                            'entity_type': entity_type, 'entity_id': entity_id,
                            'kind': kind.value, 'filename': e.name,
                            'mime': e.type or 'application/octet-stream',
                            'data': base64.b64encode(raw).decode()}):
                        notify(t('dcim.files.uploaded'), type='positive')
                        files.refresh()

                ui.upload(on_upload=_upload, auto_upload=True) \
                    .props('flat bordered dense multiple').classes('w-full')

            with ui.row().classes('justify-end'):
                ui_kit.button(t('common.close'), on_click=dialog.close) \
                    .props('no-caps').classes('button button-secondary')
        dialog.open()

    # ------------------------------------------------------- section registry --
    # One sub-page per section (see content(page)): the builders below
    # register themselves here; only the requested section is rendered.

    # =============================================================== overview
    def _overview_tab() -> None:
        @ui.refreshable
        def occupancy_cards() -> None:
            racks = _fetch('/dcim/racks')
            if not racks:
                with ui.column().classes('card w-full items-center gap-2 p-8'):
                    ui_kit.icon('inbox', size='2rem').classes('text-muted')
                    ui.label(t('dcim.empty_racks')).classes('text-muted')
                return
            with ui.row().classes('gap-4 items-start w-full flex-wrap'):
                for rack in racks:
                    occ = _fetch(f"/dcim/racks/{rack['id']}/occupancy")
                    used = sum(o['end'] - o['start'] + 1 for o in occ['occupied'])
                    total = occ['u_size'] or 1
                    pct = min(1.0, used / total)
                    color = '#f87171' if pct > 0.9 else (
                        '#fbbf24' if pct > 0.7 else '#4ade80')
                    with ui.element('div').classes('card').style(
                            'padding:14px 18px;min-width:220px;flex:1;max-width:320px;'
                            'cursor:pointer').on('click', lambda _, r=rack: _rack_visual(r)):
                        with ui.row().classes('items-center justify-between mb-2'):
                            with ui.row().classes('items-center gap-2'):
                                ui_kit.icon('view_column', size='0.9rem').classes('text-muted')
                                ui.label(rack['name']).classes('font-semi text-sm')
                            _owner_cell(rack)
                        with ui.element('div').style(
                                'height:8px;background:var(--border);'
                                'border-radius:4px;overflow:hidden'):
                            ui.element('div').style(
                                f'height:100%;width:{pct*100:.0f}%;background:{color};'
                                'transition:width .3s ease')
                        with ui.row().classes('items-center justify-between mt-2'):
                            ui.label(t('dcim.occupancy').format(
                                used=used, total=occ['u_size'])).classes('text-xs text-muted')
                            ui.label(f'{pct*100:.0f}%').classes('text-xs font-semi') \
                                .style(f'color:{color}')

        refreshers['overview'] = occupancy_cards.refresh
        occupancy_cards()








    _load_cache()
    # The KPI strip belongs to the overview dashboard; section sub-pages
    # render their own table/filters directly.
    if page == 'overview':
        kpis()

    # -- sub-page dispatch (v7.97: the sections live in views/dcim/*) ------
    if page == 'overview':
        _overview_tab()
    elif page == 'sites':
        # v8: /dcim/racks is merged INTO /dcim/sites — selecting a room
        # switches the middle pane to the 2D room plan (Carte/Plan toggle).
        dcim_sites.sites_tab(_add_rack_partial, _delete_guarded_flow,
                             _delete_room_flow, _rack_equip, _site_label,
                             _dialog_scope, admin, cache, refreshers, state)
    elif page == 'devices':
        dcim_devices.devices_tab(_attachments_dialog, _dialog_scope, admin,
                                 cache, refreshers, state)
    elif page == 'models':
        dcim_models.models_tab(_dialog_scope, admin, cache, refreshers)
