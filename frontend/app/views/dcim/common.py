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


def _room_sources_card(room: dict, admin: bool, on_change=None) -> None:
    """Electrical power SOURCES of a room — side A/B, at most two (the
    backend enforces unique room+side). A rack PDU with feed 'A' plugs
    into source A. Each source: label, type (primary/redundant — NetBox
    PowerFeed.type), supply (ac/dc — NetBox PowerFeed.supply), a UPS
    flag, and an OPTIONAL max power (NULL = unknown). Rendered inside
    the room's property card (shared by map mode and plan mode)."""
    sources = {s_['side']: s_ for s_ in (
        _fetch('/dcim/room-power-sources', params={'room_id': room['id']})
        or [])}

    def _reload() -> None:
        if on_change:
            on_change()

    def _anchor():
        container = app.storage.client.get('dialog_anchor')
        return container if container is not None else _nullcontext()

    with ui.column().classes('w-full gap-2 mt-2'):
        with ui.row().classes('w-full items-center gap-2'):
            ui_kit.icon('bolt', size='0.95rem').classes('text-muted')
            ui.label(t('dcim.source.title')).classes('text-xs text-muted') \
                .style('font-weight:600')
        for side in ('A', 'B'):
            src = sources.get(side)
            with ui.element('div').classes('w-full') \
                    .style('border:1px solid var(--border);border-radius:6px;'
                           'padding:6px 8px;'):
                with ui.row().classes('w-full items-center justify-between'):
                    _badge(side, 'badge-info' if side == 'A' else 'badge-warning')
                    if src and admin:
                        async def _del(_s=src, _side=side) -> None:
                            with _anchor():
                                ok = await confirm_dialog(
                                    t('dcim.source.delete_confirm').format(
                                        side=_side),
                                    title=t('dcim.delete'), danger=True)
                            if not ok:
                                return
                            if _call('delete',
                                     f"/dcim/room-power-sources/{_s['id']}"):
                                from views.dcim.undo import push_restore
                                push_restore('room-power-source', _s['id'])
                                notify(t('dcim.source.deleted'),
                                       type='positive')
                                _reload()
                        ui_kit.button(icon='delete', testid=f'src-del-{side}',
                                      on_click=_del) \
                            .props('flat dense round size=xs color=negative') \
                            .tooltip(t('dcim.delete'))
                ui.label(t('dcim.source.label')).classes('field-label')
                label = ui_kit.input(value=(src or {}).get('label') or '',
                                     testid=f'src-label-{side}') \
                    .props('outlined dense').classes('w-full')
                with ui.row().classes('w-full gap-2 no-wrap items-end'):
                    with ui.column().classes('gap-0 p-0').style('flex:1'):
                        ui.label(t('dcim.source.type')).classes('field-label')
                        stype = ui_kit.select(
                            {'primary': t('dcim.source.type.primary'),
                             'redundant': t('dcim.source.type.redundant')},
                            value=(src or {}).get('type') or 'primary',
                            testid=f'src-type-{side}') \
                            .props('outlined dense').classes('w-full')
                    with ui.column().classes('gap-0 p-0').style('flex:1'):
                        ui.label(t('dcim.source.supply')).classes('field-label')
                        supply = ui_kit.select(
                            {'ac': t('dcim.source.supply.ac'),
                             'dc': t('dcim.source.supply.dc')},
                            value=(src or {}).get('supply') or 'ac',
                            testid=f'src-supply-{side}') \
                            .props('outlined dense').classes('w-full')
                    with ui.column().classes('gap-0 p-0 items-center') \
                            .style('flex:none'):
                        ui.label(t('dcim.source.ups')).classes('field-label')
                        ups = ui_kit.switch(
                            value=bool((src or {}).get('ups')),
                            testid=f'src-ups-{side}')
                ui.label(t('dcim.source.max')).classes('field-label')
                maxw = ui_kit.tag(ui.number(
                    value=(src or {}).get('max_power_w'), min=0),
                    testid=f'src-max-{side}') \
                    .props('outlined dense').classes('w-full')

                def _save(_side=side, _src=src, _label=label, _t=stype,
                          _su=supply, _u=ups, _m=maxw) -> None:
                    payload = {'label': (_label.value or '').strip() or None,
                               'type': _t.value, 'supply': _su.value,
                               'ups': bool(_u.value),
                               'max_power_w': _m.value}
                    if _src is not None:
                        ok = _call('patch',
                                   f"/dcim/room-power-sources/{_src['id']}",
                                   json=payload)
                        if ok:
                            from views.dcim.undo import push_edit
                            push_edit('patch',
                                      f"/dcim/room-power-sources/{_src['id']}",
                                      {k: _src.get(k) for k in payload})
                    else:
                        payload['room_id'] = room['id']
                        payload['side'] = _side
                        created = _write('post', '/dcim/room-power-sources',
                                         json=payload)
                        ok = created is not None
                        if ok:
                            from views.dcim.undo import push_remove
                            push_remove(
                                f"/dcim/room-power-sources/{created['id']}")
                    if ok:
                        notify(t('dcim.source.saved'), type='positive')
                        _reload()

                if admin:
                    ui_kit.button(
                        t('dcim.source.save') if src
                        else t('dcim.source.add').format(side=side),
                        icon='save', testid=f'src-save-{side}',
                        on_click=_save) \
                        .props('no-caps outline size=sm') \
                        .classes('button button-secondary button-sm mt-1')
                else:
                    for c in (label, stype, supply, ups, maxw):
                        c.disable()


def room_summary_rows(room: dict, site_label: str | None,
                      racks_count: int) -> list:
    """The grey summary box of a selected ROOM's info tab — same rows in
    plan mode and map mode so the look cannot drift:
    Site, Longueur, Largeur, Hauteur, Sources électriques (count),
    Baies (count)."""
    srcs = _fetch('/dcim/room-power-sources',
                  params={'room_id': room['id']}) or []

    def _m(v) -> str:
        return f"{v:g} m" if v is not None else '—'

    return [
        (t('dcim.col.site'), site_label or '—'),
        (t('dcim.room.length'), _m(room.get('length_m'))),
        (t('dcim.room.width'), _m(room.get('width_m'))),
        (t('dcim.room.height'), _m(room.get('height_m'))),
        (t('dcim.col.power_sources'), str(len(srcs))),
        (t('dcim.col.racks'), str(racks_count)),
    ]


def rack_power_tab(rack: dict, admin: bool, cache: dict, on_change,
                   add_pdu_dialog) -> None:
    """'Électricité' tab of a selected rack's property panel (plan page,
    right panel): feeds A/B with utilization gauges and the room power
    source of each side, the rack's MAX POWER (the only editable power
    field — it deliberately left the info tab), the PDU list with
    add/remove, and the power connections with unlink.

    testids are prefixed 'pp-' (props panel) so they never collide with
    the equip pane's power card ('power-*' testids, same data)."""
    power = _fetch(f"/dcim/racks/{rack['id']}/power") or {}
    # RackPowerPduOut exposes device_id (not id)
    pdu_by_id = {p['device_id']: p for p in power.get('pdus', [])}
    racked = {d['id']: d for d in (
        _fetch('/dcim/devices', params={'rack_id': rack['id']}) or [])}

    def _anchor():
        container = app.storage.client.get('dialog_anchor')
        return container if container is not None else _nullcontext()

    with ui.column().classes('w-full gap-2'):
        with ui_kit.tag(ui.row().classes('items-center gap-2 w-full'),
                        testid='pp-power-card'):
            ui_kit.icon('power', size='1rem').classes('text-muted')
            ui.label(t('dcim.power.title')) \
                .classes('text-sm').style('font-weight:600')

        # -- feeds A/B: gauge + source of the side --------------------------
        for u in power.get('utilization', []):
            side = u['side']
            pct = float(u.get('pct') or 0)
            color = ('#ef4444' if pct >= 80
                     else ('#f59e0b' if pct >= 60 else '#22c55e'))
            with ui_kit.tag(ui.row().classes(
                    'items-center gap-2 w-full no-wrap'),
                    testid=f'pp-power-feed-{side}'):
                ui.label(u.get('label') or side).classes('text-xs')
                with ui.element('div').classes('power-util-bar'):
                    ui.element('div').classes('power-util-fill') \
                        .style(f'width:{min(pct, 100):.0f}%;'
                               f'background:{color};')
                ui_kit.tag(ui.label(t('dcim.power.util').format(
                    pct=round(pct), watts=round(u.get('watts') or 0),
                    cap=round(u.get('capacity_w') or 0)))
                    .classes('text-xs text-muted'),
                    testid=f'pp-power-util-{side}')
            _src = u.get('source')
            if _src:
                _bits = [_src.get('label') or side,
                         t(f"dcim.source.type.{_src.get('type') or 'primary'}"),
                         t(f"dcim.source.supply.{_src.get('supply') or 'ac'}")]
                if _src.get('ups'):
                    _bits.append(t('dcim.source.ups_short'))
                _bits.append(f"{round(_src['max_power_w'])} W"
                             if _src.get('max_power_w')
                             else t('dcim.source.max_unknown'))
                _srctxt = ' · '.join(_bits)
            else:
                _srctxt = t('dcim.source.none').format(side=side)
            ui_kit.tag(ui.label(_srctxt).classes('text-xs text-muted'),
                       testid=f'pp-power-src-{side}')

        # -- rack max power: editable HERE (not in the info tab) -------------
        ui.element('div').classes('divider my-1')
        ui.label(t('dcim.col.max_power_w')).classes('field-label')
        _init_max = rack.get('max_power_w')
        maxw = ui_kit.tag(ui.number(value=_init_max, min=0),
                          testid='pp-rack-max') \
            .props('outlined dense').classes('w-full')

        def _save_max() -> None:
            if _call('patch', f"/dcim/racks/{rack['id']}",
                     json={'max_power_w': maxw.value}):
                from views.dcim.undo import push_edit
                push_edit('patch', f"/dcim/racks/{rack['id']}",
                          {'max_power_w': _init_max})
                notify(t('dcim.saved'), type='positive')
                if on_change:
                    on_change()

        max_save = ui_kit.button(t('common.save'), icon='save',
                                 testid='pp-rack-max-save',
                                 on_click=_save_max) \
            .props('no-caps').classes('button button-primary button-sm')
        max_save.disable()

        def _sync_max() -> None:
            (max_save.enable if maxw.value != _init_max
             else max_save.disable)()

        maxw.on_value_change(lambda _e: _sync_max())
        if not admin:
            maxw.disable()
            max_save.set_visibility(False)

        # -- PDUs of this rack: list + remove + add --------------------------
        ui.element('div').classes('divider my-1')
        ui.label(t('dcim.power.pdus_title')) \
            .classes('text-xs text-muted').style('font-weight:600')
        pdus = power.get('pdus', [])
        if not pdus:
            ui.label(t('dcim.power.no_pdu')).classes('text-xs text-muted')
        for p in pdus:
            _pid = p['device_id']
            with ui_kit.tag(ui.row().classes(
                    'items-center gap-1 w-full no-wrap'),
                    testid=f"pp-pdu-{_pid}"):
                ui_kit.icon('power', size='0.9rem').classes('text-muted')
                ui.label(f"{p.get('hostname') or _pid}"
                         f" · {t('dcim.col.feed')} {p.get('feed') or '—'}"
                         f" · {p.get('side') or '—'}"
                         + (f" · {round(p['max_power_w'])} W"
                            if p.get('max_power_w') else '')) \
                    .classes('text-xs')
                if admin:
                    ui_kit.button(icon='edit',
                                  testid=f"pp-pdu-edit-{_pid}",
                                  on_click=lambda _pid=_pid: add_pdu_dialog(
                                      rack, cache, on_change,
                                      pdu=racked.get(_pid))) \
                        .props('flat dense round size=xs') \
                        .tooltip(t('dcim.tip.edit_pdu'))

                    async def _rm(_p=p, _pid=_pid) -> None:
                        with _anchor():
                            ok = await confirm_dialog(
                                t('dcim.power.remove_pdu_confirm').format(
                                    name=_p.get('hostname') or _pid),
                                title=t('dcim.delete'), danger=True)
                        if not ok:
                            return
                        if _call('delete', f"/dcim/devices/{_pid}"):
                            from views.dcim.undo import push_restore
                            push_restore('device', _pid)
                            notify(t('dcim.power.pdu_removed'),
                                   type='positive')
                            if on_change:
                                on_change()
                    ui_kit.button(icon='delete',
                                  testid=f"pp-pdu-remove-{_pid}",
                                  on_click=_rm) \
                        .props('flat dense round size=xs color=negative') \
                        .tooltip(t('dcim.tip.remove_pdu'))
        if admin:
            ui_kit.button(t('dcim.power.add_pdu'), icon='add',
                          testid='pp-add-pdu',
                          on_click=lambda: add_pdu_dialog(
                              rack, cache, on_change)) \
                .props('no-caps outline size=sm') \
                .classes('button button-secondary button-sm')

        # -- connections (outlet -> PSU) with unlink -------------------------
        conns = power.get('connections', [])
        if conns:
            ui.element('div').classes('divider my-1')
            ui.label(t('dcim.power.connections')) \
                .classes('text-xs text-muted').style('font-weight:600')
        for c in conns:
            pname = (pdu_by_id.get(c['pdu_id']) or {}).get(
                'hostname') or f"PDU {c['pdu_id']}"
            dname = (racked.get(c['device_id']) or {}).get(
                'hostname') or f"#{c['device_id']}"
            with ui_kit.tag(ui.row().classes(
                    'items-center gap-1 w-full no-wrap'),
                    testid=f"pp-power-conn-{c['id']}"):
                ui_kit.icon('cable', size='0.9rem').classes('text-muted')
                ui.label(f"{pname} #{c['outlet_index']} → "
                         f"{dname} PSU{c['psu_index']}").classes('text-xs')
                if admin:
                    def _unlink(_c=c) -> None:
                        if _call('delete',
                                 f"/dcim/power-connections/{_c['id']}"):
                            notify(t('dcim.power.link_deleted'),
                                   type='positive')
                            if on_change:
                                on_change()
                    ui_kit.button(icon='close',
                                  testid=f"pp-power-unlink-{c['id']}",
                                  on_click=_unlink) \
                        .props('flat dense round size=sm')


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
