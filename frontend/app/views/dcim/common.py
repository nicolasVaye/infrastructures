"""Shared helpers for the DCIM modules (v7.97 split step 2).

Every section module (sites, racks, devices, models, rack_view) and the
dcim_content orchestrator import their API/UI helpers and the static
assets from here — the single import point keeps the split modules in
sync with the module-level vocabulary of the former monolith.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
from contextlib import nullcontext as _nullcontext
from pathlib import Path

from nicegui import app, ui

import ui_kit

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.notifications import dismiss_toast, notify, notify_ongoing
from core.database import get_session, set_ui_pref
from models.enums import UserRole
from services.i18n import t
from views._common import page_header, safe_auto_refresh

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

POLL_SECONDS = 30.0

# -- Per-cycle fetch deduplication (v8.0 perf pass) --------------------------
# Within ONE refresh cycle (a build, or an SSE bump + refetch), several
# refreshables used to fetch the SAME list (racks+devices were loaded
# twice on /dcim/racks). _fetch_cached dedupes for TTL_SECONDS while
# the epoch is unchanged; the epoch is bumped by every successful WRITE
# and by every INCOMING SSE signal (dcim_refresh_counter move), so a
# cycle never serves data older than the change that triggered it.
import time as _time

TTL_SECONDS = 5.0
_fetch_epoch = 0


def _bump_fetch_epoch() -> None:
    global _fetch_epoch
    _fetch_epoch += 1


def _fetch_cached(cache: dict, path: str, params: dict | None = None,
                  ttl: float = TTL_SECONDS):
    """_fetch with per-page-cycle deduplication: same (path, params)
    within the TTL and the current epoch = ONE wire request, however
    many refreshables ask for it. Destructive-action prechecks must
    stay on plain _fetch: a stale "empty" answer could allow a delete."""
    store = cache.setdefault('_ttl', {})
    key = path + ('?' + '&'.join(f'{a}={b}'
                                 for a, b in sorted((params or {}).items()))
                  if params else '')
    entry = store.get(key)
    if (entry is not None and entry[0] == _fetch_epoch
            and (_time.time() - entry[1]) < ttl):
        return entry[2]
    data = _fetch(path, params=params) if params else _fetch(path)
    store[key] = (_fetch_epoch, _time.time(), data)
    return data
































def persist_dcim_state(state: dict) -> None:
    """Mirror the /dcim/sites view state (selection + middle-pane mode +
    tree folds) into the per-user UI prefs (users.ui_prefs via
    /me/ui-prefs), so it survives navigation between the /dcim/* pages,
    a reload, or a logout/login. Called on every selection/mode change."""
    try:
        set_ui_pref('dcim-view', {
            'site': state.get('selected'),
            'room': state.get('selected_room'),
            'rack': state.get('selected_rack'),
            'stock': state.get('selected_stock'),
            'filter_room': state.get('filter_room'),
            'mode': state.get('middle_mode'),
            'collapsed_sites': sorted(state.get('collapsed_sites') or []),
            'collapsed_rooms': sorted(state.get('collapsed_rooms') or []),
        })
    except Exception:  # noqa: BLE001 — persistence must never break the UI
        pass


def restore_dcim_state(state: dict, cache: dict) -> dict:
    """Re-apply the persisted /dcim/sites view state to a freshly built
    state dict. Stale ids (deleted site/room/rack/stock since the last
    save) are dropped. Returns the VALIDATED saved selection so the
    caller can set the map fly target."""
    saved = app.storage.user.get('dcim-view')
    if not isinstance(saved, dict):
        return {}
    sites = cache.get('sites') or []
    rooms = cache.get('rooms') or []
    racks = _fetch_cached(cache, '/dcim/racks') or []
    stocks = _fetch_cached(cache, '/dcim/stocks') or []
    site_ids = {s['id'] for s in sites}
    room_by_id = {r['id']: r for r in rooms}
    site = saved.get('site')
    room = saved.get('room')
    rack = saved.get('rack')
    stock = saved.get('stock')
    if site not in site_ids:
        site = None
    if room not in room_by_id or (site is not None
                                  and room_by_id[room].get('site_id') != site):
        room = None
    if site is None and room is not None:
        site = room_by_id[room].get('site_id')
    if rack is not None and not any(r['id'] == rack
                                    and r.get('room_id') == room
                                    for r in racks):
        rack = None
    if stock is not None and not any(s['id'] == stock
                                     and s.get('room_id') == room
                                     for s in stocks):
        stock = None
    # Middle-pane mode: each selection KIND (site / room / rack / stock)
    # has its OWN persisted toggle choice (dcim-mode-<kind>, legacy
    # 'dcim-middle-mode' as fallback). The saved mode is kept when it is
    # renderable for the restored kind ('stock' needs a stock, 'plan'
    # needs a room, a bare site only shows the map); otherwise the kind's
    # pref — or its default — applies.
    if stock is not None:
        kind, default = 'stock', 'stock'
    elif rack is not None:
        # v8.x: a restored rack selection lands in 'equip' mode (the rack
        # view lives in the middle pane now)
        kind, default = 'rack', 'equip'
    elif room is not None:
        kind, default = 'room', 'plan'
    else:
        kind, default = 'site', 'map'
    valid = {'site': ('map',), 'room': ('map', 'plan'),
             'rack': ('map', 'plan', 'equip'), 'stock': ('map', 'stock')}[kind]
    mode = saved.get('mode')
    if mode not in valid:
        mode = app.storage.user.get(
            f'dcim-mode-{kind}',
            app.storage.user.get('dcim-middle-mode', default))
        if mode not in valid:
            mode = default
    collapsed_sites = {c for c in (saved.get('collapsed_sites') or [])
                       if c in site_ids}
    collapsed_rooms = {c for c in (saved.get('collapsed_rooms') or [])
                       if c in room_by_id}
    # The selected site/room must stay VISIBLE in the tree.
    if site is not None:
        collapsed_sites.discard(site)
    if room is not None:
        collapsed_rooms.discard(room)
        if site is not None:
            collapsed_sites.discard(site)
    state['selected'] = site
    state['selected_room'] = room
    state['filter_room'] = room if room is not None else None
    state['selected_rack'] = rack
    state['selected_stock'] = stock
    state['middle_mode'] = mode
    state['collapsed_sites'] = collapsed_sites
    state['collapsed_rooms'] = collapsed_rooms
    return {'site': site, 'room': room, 'rack': rack, 'stock': stock,
            'mode': mode}


def _is_admin() -> bool:
    return app.storage.user.get('role') == UserRole.ADMIN.value

























def _fetch(path: str, **kwargs):
    """One REST call; revoked sessions stop silently (heartbeat redirects)."""
    from shared.client.sync_client import ApiError
    try:
        with get_session() as api:
            return api.get(path, **kwargs)
    except ApiError as exc:
        if getattr(exc, 'status_code', None) == 401:
            return []
        raise


def _api_error_toast(exc) -> None:
    """Shared ApiError UX: the 403 'Elevation required' marker opens the
    elevation dialog with the localized message; the well-known backend
    placement errors (409 overlap / 422 no-fit) are mapped to localized
    messages; anything else shows the backend detail as a negative toast."""
    detail = str(getattr(exc, 'detail', exc)) or str(exc)
    from components import elevation
    if elevation.is_elevation_error(detail):
        notify(t('elevate.required'), type='warning',
               title=t('elevate.title'))
        elevation.open_dialog()
        return
    m = re.match(r"^U overlap with device #(\d+) \(U(\d+)-(\d+)\)$", detail)
    if m:
        notify(t('dcim.rack.overlap_u').format(
            dev=m.group(1), a=m.group(2), b=m.group(3)),
            type='negative', title=t('dcim.error'))
        return
    m = re.match(
        r"^device does not fit: U(\d+)-(\d+) exceeds rack size \((\d+)U\)$",
        detail)
    if m:
        notify(t('dcim.rack.no_fit').format(
            a=m.group(1), b=m.group(2), n=m.group(3)),
            type='negative', title=t('dcim.error'))
        return
    notify(detail, type='negative', title=t('dcim.error'))


def _call(method: str, path: str, **kwargs) -> bool:
    """Write call with a user-facing error toast (backend detail wins)."""
    from shared.client.sync_client import ApiError
    try:
        with get_session() as api:
            getattr(api, method)(path, **kwargs)
        _bump_fetch_epoch()  # our own write: nothing cached is fresh now
        return True
    except ApiError as exc:
        _api_error_toast(exc)
        return False


def _write(method: str, path: str, **kwargs):
    """Write call returning the parsed payload (None on failure) — used
    where the caller needs the created record (undo of an add)."""
    from shared.client.sync_client import ApiError
    try:
        with get_session() as api:
            result = getattr(api, method)(path, **kwargs)
            _bump_fetch_epoch()  # our own write: nothing cached is fresh now
            return result
    except ApiError as exc:
        _api_error_toast(exc)
        return None


def _badge(label: str, cls: str) -> None:
    with ui.element('span').classes(f'badge {cls}'):
        ui.label(label).classes('text-xs')


def _owner_cell(entity: dict) -> None:
    if entity.get('owner_type') == 'tenant':
        suffix = f" #{entity['owner_tenant_id']}" if entity.get('owner_tenant_id') else ''
        _badge(t('dcim.owner.tenant') + suffix, 'badge-info')
    else:
        _badge(t('dcim.owner.operator'), 'badge-success')


# DOM id of the PERSISTENT "move in progress" toast (notify_ongoing).
# Fixed id: the move toast must be dismissable WITHOUT the Python handle
# — after a SPA navigation the page state is gone but the toast (living
# on <body>) survives until with_base_layout kills it on the next build.
_MOVE_TOAST_ID = 'dcim-move-toast'


def _act(icon: str, event: str, color: str = 'primary',
         html: str | None = None) -> dict:
    # 'tip' feeds the <q-tooltip> in _ACTIONS_SLOT — the /settings tables
    # explain their action buttons on hover, DCIM must too. ``html``
    # replaces the Material icon with an inline SVG (the room picto on
    # the sites tree "add a room" action).
    return {'icon': icon, 'event': event, 'color': color,
            'html': html, 'tip': t(f'dcim.tip.{event}')}


# Section titles for the sub-pages (one-liner per page; the overview
# keeps the DCIM hub title). Keys reuse the former tab labels.
_SECTION_TITLES = {'sites': 'dcim.tab.sites', 'racks': 'dcim.tab.racks',
                   'devices': 'dcim.tab.devices', 'models': 'dcim.tab.models'}


def _room_min_extent(racks: list, rack_models: list) -> tuple[float, float]:
    """Minimum (width, length) in meters for a room to contain every
    PLACED rack — footprint rotation-aware, same convention as the
    backend's _check_placement (width_mm/depth_mm, defaults 600x1000,
    swapped at 90/270). THE shared rule for every resize path: the plan
    edges CLAMP to it, the dimensions dialog VALIDATES against it (and
    the backend arbitrates the same constraint with a 422 — a dialog
    resize once left racks outside the room).
    """
    w = l = 0.0
    for r in racks:
        if r.get('x_m') is None or r.get('y_m') is None:
            continue
        m = next((x for x in rack_models or []
                  if x['id'] == r.get('rack_model_id')), {})
        fw = (m.get('width_mm') or 600) / 1000.0
        fd = (m.get('depth_mm') or 1000) / 1000.0
        if (r.get('rotation') or 0) in (90, 270):
            fw, fd = fd, fw
        w = max(w, float(r['x_m']) + fw)
        l = max(l, float(r['y_m']) + fd)
    return max(w, 1.0), max(l, 1.0)


# -- address <-> map-pin consistency ------------------------------------------
# When the room's stored ADDRESS geocodes far from its stored GPS point,
# the pin and the address disagree: the address field is marked (pastel
# orange background + tooltip, see .address-mismatch in global-css.css).
ADDRESS_MISMATCH_M = 100.0  # meters — street-level geocoding accuracy is
                            # ~10-50 m, so 100 m means a real mismatch


async def mark_address_mismatch(field, room: dict) -> None:
    """Mark ``field`` (the room's address input) when the room's address
    forward-geocodes more than ADDRESS_MISMATCH_M away from its stored
    coordinates. Runs as a background task from the room property cards
    (the geocode is a cached Nominatim round-trip, run in a thread).
    Silently does nothing when it cannot be decided (no address, no
    coords, geocode failure) — the field just stays neutral."""
    try:
        addr = (room.get('address') or '').strip()
        lat, lon = room.get('latitude'), room.get('longitude')
        if not addr or lat is None or lon is None:
            return
        pt = await asyncio.to_thread(_geocode, addr)
        if not pt:
            return
        if _dist_m((float(lat), float(lon)), pt) > ADDRESS_MISMATCH_M:
            field.classes('address-mismatch')
            # nested q-tooltip: it targets its PARENT element — the
            # Element.tooltip() helper targets '#c<id>', but Quasar's
            # q-field root label does not carry that id attribute, so
            # the target selector would match nothing.
            with field:
                ui_kit.tooltip(t('dcim.room.address_mismatch'))
            field.update()
    except Exception:  # noqa: BLE001 — panel already closed / offline
        pass


# -- named stocks of a room ----------------------------------------------------
def _room_stocks(cache: dict, room_id: int) -> list:
    """Stocks attached to one room (cached per fetch cycle)."""
    return _fetch_cached(cache, '/dcim/stocks',
                         params={'room_id': room_id}) or []


def _site_stock_ids(cache: dict, site_id) -> set:
    """Ids of every stock whose room belongs to ``site_id`` — the set a
    room of this site is ALLOWED to rack devices from (the same-site
    rule, enforced again by the backend on every placement)."""
    rooms = _fetch_cached(cache, '/dcim/rooms') or []
    room_site = {r['id']: r.get('site_id') for r in rooms}
    stocks = _fetch_cached(cache, '/dcim/stocks') or []
    return {s['id'] for s in stocks if room_site.get(s['room_id']) == site_id}


def _stocks_section(cache: dict, room: dict, admin: bool,
                    on_change=None) -> None:
    """Named stocks attached to a ROOM, rendered inside the room's
    property card (shared by the /dcim/sites map-mode card and the
    plan-mode card): list with device counts + admin add/delete.
    Dialogs are created in the client's stable dialog anchor so a panel
    refresh never closes them."""
    stocks = _room_stocks(cache, room['id'])

    def _reload() -> None:
        if on_change:
            on_change()

    def _anchor():
        container = app.storage.client.get('dialog_anchor')
        return container if container is not None else _nullcontext()

    def _add_stock() -> None:
        with _anchor():
            dlg = EditDialog(t('dcim.stock.add'))
        name = dlg.text(t('dcim.stock.name'), required=True)

        def _save() -> None:
            created = _write('post', '/dcim/stocks',
                             json={'room_id': room['id'],
                                   'name': (name.value or '').strip()})
            if created:
                dlg.close()
                notify(t('dcim.saved'), type='positive')
                _reload()

        dlg.track(name)
        dlg.footer(_save, save_label=t('common.create'))
        dlg.open()

    async def _delete_stock(stock: dict) -> None:
        with _anchor():
            ok = await confirm_dialog(
                t('dcim.stock.delete_confirm').format(name=stock['name']),
                title=t('dcim.delete'), danger=True)
        if not ok:
            return
        if _call('delete', f"/dcim/stocks/{stock['id']}"):
            from views.dcim.undo import push_restore
            push_restore('stock', stock['id'])  # soft delete: undo = restore
            notify(t('dcim.stock.deleted'), type='positive')
            _reload()

    with ui.column().classes('w-full gap-1 mt-2'):
        with ui.row().classes('w-full items-center justify-between'):
            ui.label(t('dcim.stock.title')).classes('text-xs text-muted')
            if admin:
                ui_kit.button(icon='add', on_click=_add_stock) \
                    .props('flat dense round size=sm color=primary') \
                    .tooltip(t('dcim.stock.add'))
        if not stocks:
            ui.label(t('dcim.stock.empty')).classes('text-xs text-muted')
        for s in stocks:
            with ui.row().classes('w-full items-center justify-between'):
                ui.label(s['name']).classes('text-xs') \
                    .style('overflow:hidden;text-overflow:ellipsis;'
                           'white-space:nowrap;max-width:70%')
                with ui.row().classes('items-center no-wrap'):
                    ui.label(t('dcim.stock.count').format(
                        n=s.get('device_count', 0))) \
                        .classes('text-xs text-muted')
                    if admin:
                        ui_kit.button(icon='delete',
                                  on_click=lambda _s=s: _delete_stock(_s)) \
                            .props('flat dense round size=sm color=negative') \
                            .tooltip(t('dcim.delete'))
