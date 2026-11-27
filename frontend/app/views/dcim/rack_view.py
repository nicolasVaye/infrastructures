"""Rack view (front/rear elevation + stock catalog) and the rack
edit/add dialogs."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from pathlib import Path

from nicegui import app, ui
from nicegui.elements.tooltip import Tooltip

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.notifications import dismiss_toast, notify, notify_ongoing
from core.database import get_session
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
    LOOSE_ZONE_TINT,
)

from views.dcim.common import (  # noqa: F401
    POLL_SECONDS, _MOVE_TOAST_ID, _SECTION_TITLES,
    _act, _api_error_toast, _badge, _call, _fetch,
    _fetch_cached,
    _is_admin, _owner_cell, _room_stocks, _site_stock_ids,  _write,
)
from views.dcim.undo import push_edit, push_remove

# ================================================================== racks
def rack_visual(_dialog_scope, _rack_dialog, admin, cache,
                rack: dict) -> None:
    """Graphical rack view: front/rear elevation with the model photos,
    and for admins drag & drop of devices between U slots (native HTML5
    DnD, the Trello-cards pattern: draggable blocks + dragover.prevent /
    drop slots). The backend re-validates every placement (fit + overlap)
    and answers 409/422 → error toast, the map simply stays as it was."""
    dragged: dict = {'id': None, 'height': 1, 'racked': False}
    # Dark text on a translucent white pill: readable on the flat accent
    # background AND on top of a device photo.
    _TAG = ('color:#111;background:rgba(255,255,255,.85);border-radius:3px;'
            'padding:0 4px;white-space:nowrap;overflow:hidden;'
            'text-overflow:ellipsis')
    # open/closed state of the "other stocks of the site" expansion — kept
    # across elevation() refreshes so it does not snap shut after a drop
    other_open = {'v': False}

    # One U = U_PX px, for the free SLOTS, the racked BLOCKS and the U-number
    # gutter alike: a 4U device is then exactly as tall as 4 slots (the
    # drop footprint matches what the eye sees). NetBox's rack elevations
    # work the same way (devices drawn at their true U height).
    U_PX = 20
    # Green outline on the hovered free U + on the whole drop footprint
    # while dragging (the .rack-u-hl class is toggled by the delegated
    # dragover listener below, per face column).
    ui.add_css('''
.rack-u-slot:hover, .rack-u-slot.rack-u-hl {
    box-shadow: inset 0 0 0 2px #22c55e !important;
    border-color: #22c55e !important;
    background: rgba(34, 197, 94, 0.14) !important;
    position: relative;
    z-index: 2;
}
/* overlapping footprint: RED (the backend would 409) — slots AND the
   racked blocks it intersects */
.rack-u-bad {
    box-shadow: inset 0 0 0 3px #ef4444 !important;
    border-color: #ef4444 !important;
    position: relative;
    z-index: 2;
}
.rack-u-slot.rack-u-bad {
    background: rgba(239, 68, 68, 0.16) !important;
}
.rack-u-gutter {
    user-select: none;
}
/* stock drop targets (right panel): GREEN outline while a device is
   dragged over a valid stock group / the loose area */
.stock-drop-target {
    border-radius: 6px;
}
.stock-drop-target.stock-hl {
    box-shadow: inset 0 0 0 2px #22c55e !important;
    background: rgba(34, 197, 94, 0.14) !important;
    position: relative;
    z-index: 2;
}
.stock-drop-target.stock-bad {
    box-shadow: inset 0 0 0 3px #ef4444 !important;
    position: relative;
    z-index: 2;
}
''')
    ui.run_javascript('''
if (!window.__rackDndHl) {
  window.__rackDndHl = true;
  document.addEventListener('dragstart', e => {
    const el = e.target.closest ? e.target.closest('[data-rack-h]') : null;
    window.__rackDragH = el ? (parseInt(el.getAttribute('data-rack-h')) || 1) : 0;
  }, true);
  document.addEventListener('dragend', () => {
    window.__rackDragH = 0;
    document.querySelectorAll(
      '.rack-u-hl, .rack-u-bad, .stock-hl, .stock-bad')
      .forEach(x => x.classList.remove(
        'rack-u-hl', 'rack-u-bad', 'stock-hl', 'stock-bad'));
  }, true);
  document.addEventListener('dragover', e => {
    document.querySelectorAll(
      '.rack-u-hl, .rack-u-bad, .stock-hl, .stock-bad')
      .forEach(x => x.classList.remove(
        'rack-u-hl', 'rack-u-bad', 'stock-hl', 'stock-bad'));
    const h = window.__rackDragH || 0;
    // stock drop target under the cursor (a named stock group or the
    // loose area): GREEN while a device is dragged — every stock shown
    // in this zone satisfies the same-site rule, so it is always valid
    const tgt = e.target.closest ? e.target.closest('.stock-drop-target') : null;
    if (tgt && h) tgt.classList.add('stock-hl');
    const slot = e.target.closest ? e.target.closest('.rack-u-slot') : null;
    if (!slot || !h) return;
    const face = slot.closest('[data-face]');
    if (!face) return;
    const maxU = parseInt(face.getAttribute('data-u-size')) || 42;
    const u = parseInt(slot.getAttribute('data-u'));
    let start = Math.min(u - h + 1, maxU - h + 1);
    if (start < 1) start = 1;
    const end = start + h - 1;
    // occupied U ranges of this face (data-occupied="1-4,20-21"): if the
    // footprint intersects one, the highlight goes RED, not green
    const occ = (face.getAttribute('data-occupied') || '')
      .split(',').filter(Boolean).map(r => r.split('-').map(Number));
    const bad = occ.some(([a, b]) => start <= b && a <= end);
    face.querySelectorAll('.rack-u-slot').forEach(s => {
      const su = parseInt(s.getAttribute('data-u'));
      if (su >= start && su <= end)
        s.classList.add(bad ? 'rack-u-bad' : 'rack-u-hl');
    });
    if (bad) face.querySelectorAll('[data-u-start]').forEach(b => {
      const a = parseInt(b.getAttribute('data-u-start'));
      const z = parseInt(b.getAttribute('data-u-end'));
      if (a <= end && z >= start) b.classList.add('rack-u-bad');
    });
  }, true);
  // live search filter for the stock zone (right panel): hides chips that
  // do not match, and folds away category/stock groups left empty
  if (!window.__stockFilterJs) {
    window.__stockFilterJs = true;
    document.addEventListener('input', e => {
      const inp = e.target.closest
        ? e.target.closest('.stock-search input') : null;
      if (!inp) return;
      const q = (inp.value || '').trim().toLowerCase();
      document.querySelectorAll('.stock-drop-zone [data-search]')
        .forEach(c => {
          const hay = c.getAttribute('data-search') || '';
          c.style.display = (!q || hay.includes(q)) ? '' : 'none';
        });
      document.querySelectorAll(
        '.stock-drop-zone .stock-group, .stock-drop-zone .stock-cat-group')
        .forEach(g => {
          const chips = [...g.querySelectorAll('[data-search]')];
          const anyVis = chips.some(c => c.style.display !== 'none');
          g.style.display = (chips.length && !anyVis) ? 'none' : '';
        });
    }, true);
  }
}
''')

    with _dialog_scope(), ui.dialog() as dialog, ui.column().classes('login-card gap-3') \
            .style('min-width:1060px;max-width:1240px'):
        with ui.row().classes('items-center gap-2'):
            ui.icon('view_module', size='1.2rem').classes('text-muted')
            ui.label(rack['name']).classes('section-title')
            _owner_cell(rack)

        def _drop(u: int) -> None:
            # The U the block is dropped on becomes its TOP U, clamped to
            # the rack height exactly like the green drag footprint.
            if dragged['id'] is None:
                return
            u_size = dragged.get('u_size') or 42
            h = dragged['height']
            start = max(1, min(u - h + 1, u_size - h + 1))
            payload: dict = {'rack_position_start': start}
            if not dragged['racked']:
                payload['rack_id'] = rack['id']
            if _call('patch', f"/dcim/devices/{dragged['id']}", json=payload):
                dragged.update(id=None, height=1, racked=False)
                notify(t('dcim.drag.moved'), type='positive')
                elevation.refresh()

        def _unrack() -> None:
            # Drop on the STOCK zone: send the dragged RACKED device back
            # to stock (rack_id + position cleared, status 'stock'). When
            # the rack's room has named stocks, the device lands in the
            # FIRST one (the backend enforces the same-site rule anyway).
            if dragged['id'] is None or not dragged['racked']:
                return
            payload: dict = {'rack_id': None, 'rack_position_start': None,
                             'status': 'stock'}
            room_stocks = _room_stocks(cache, rack['room_id'])
            if room_stocks:
                payload['stock_id'] = room_stocks[0]['id']
            if _call('patch', f"/dcim/devices/{dragged['id']}", json=payload):
                dragged.update(id=None, height=1, racked=False)
                notify(t('dcim.drag.unracked'), type='positive')
                elevation.refresh()

        def _drop_to_stock(sid: str) -> None:
            # Drop on a SPECIFIC stock group (data-stock="<id>") or on the
            # loose area (data-stock="loose" = empty stock): unrack the
            # dragged device there, or move an already-stocked chip from
            # one stock to another. The backend re-checks the same-site
            # rule (409 → error toast, the view stays as it was).
            if dragged['id'] is None:
                return
            payload: dict = {'stock_id': None if sid == 'loose' else int(sid)}
            if dragged['racked']:
                payload.update(rack_id=None, rack_position_start=None,
                               status='stock')
            was_racked = dragged['racked']
            if _call('patch', f"/dcim/devices/{dragged['id']}", json=payload):
                dragged.update(id=None, height=1, racked=False)
                notify(t('dcim.drag.unracked') if was_racked
                       else t('dcim.drag.moved'), type='positive')
                if sid != 'loose':
                    room_stock_ids = {st['id'] for st in
                                      _room_stocks(cache, rack['room_id'])}
                    if int(sid) not in room_stock_ids:
                        # dropped into an "other stock of the site":
                        # unfold that expansion so the device is visible
                        other_open['v'] = True
                elevation.refresh()

        # v8.0 perf pass: the view is shared by the overview and the racks
        # page — it must NOT rely on the page's preloaded cache keys, it
        # fetches its own lists through the per-cycle dedup cache.
        device_models = _fetch_cached(cache, '/dcim/device-models')
        rack_models = _fetch_cached(cache, '/dcim/rack-models')

        @ui.refreshable
        def elevation() -> None:
            occ = _fetch(f"/dcim/racks/{rack['id']}/occupancy")
            devices = _fetch_cached(cache, '/dcim/devices')
            racked = {d['id']: d for d in devices
                      if d.get('rack_id') == rack['id']}
            # STOCK zone = devices of the stocks of the rack's room's
            # SITE (the same-site rule) + loose spares (stock_id NULL,
            # the legacy global stock). A stock of ANOTHER site never
            # shows up here — and the backend rejects racking it anyway.
            rooms = _fetch_cached(cache, '/dcim/rooms') or []
            room = next((r for r in rooms if r['id'] == rack['room_id']),
                        {})
            allowed = _site_stock_ids(cache, room.get('site_id'))
            all_stocks = _fetch_cached(cache, '/dcim/stocks') or []
            # STOCK zone groups, in display order: the stocks of the
            # rack's OWN room first (each with its name), then the OTHER
            # stocks of the same site (collapsed), then the loose spares
            # (stock_id NULL). A stock of ANOTHER site never shows up
            # here — and the backend rejects racking it anyway.
            room_stocks = [s for s in all_stocks
                           if s['room_id'] == rack['room_id']]
            other_stocks = [s for s in all_stocks
                            if s['id'] in allowed
                            and s['room_id'] != rack['room_id']]
            by_stock: dict = {}
            loose: list = []
            for d in devices:
                if d.get('rack_id'):
                    continue
                sid = d.get('stock_id')
                if sid is None:
                    loose.append(d)
                elif sid in allowed:
                    by_stock.setdefault(sid, []).append(d)
            heights = {m['id']: m.get('height_u') or 1
                       for m in device_models or []}
            # One photo attachment id per face per model, for the blocks.
            images: dict = {}
            for d in list(racked.values()):
                mid = d.get('device_model_id')
                if mid and mid not in images:
                    atts = _fetch('/dcim/attachments', params={
                        'entity_type': 'device_model', 'entity_id': mid})
                    images[mid] = {
                        face: next((a['id'] for a in atts
                                   if a['kind'] == f'image_{face}'), None)
                        for face in ('front', 'rear')
                    }
            u_size = occ.get('u_size') or 42
            dragged['u_size'] = u_size
            cover = {}
            for o in occ['occupied']:
                for u in range(o['start'], o['end'] + 1):
                    cover[u] = o

            with ui.row().classes('gap-3 items-start'):
                for face in ('front', 'rear'):
                    with ui.column().classes('gap-0 p-0'):
                        ui.label(t(f'dcim.face.{face}')) \
                            .classes('text-xs text-muted mb-1')
                        occ_attr = ','.join(
                            f"{o['start']}-{o['end']}" for o in occ['occupied'])
                        with ui.row().classes('gap-1 items-start no-wrap') \
                                .props(f'data-face="{face}" '
                                       f'data-u-size="{u_size}"'
                                       + (f' data-occupied="{occ_attr}"'
                                          if occ_attr else '')):
                            with ui.column().classes('gap-0 p-0 w-[260px]'):
                                u = u_size
                                while u >= 1:
                                    if u in cover:
                                        o = cover[u]
                                        h = o['end'] - o['start'] + 1
                                        d = racked.get(o['device_id']) or {}
                                        mid = d.get('device_model_id')
                                        aid = (images.get(mid) or {}).get(face)
                                        dm = next((x for x in device_models or []
                                                   if x['id'] == mid), None)
                                        if aid:
                                            bg = (f"background:url("
                                                  f"'/dcim-attachment/{aid}?inline=1')"
                                                  ' center/cover no-repeat,'
                                                  ' var(--accent)')
                                        else:
                                            entry = _lib_match(
                                                'device',
                                                dm.get('brand') if dm else '',
                                                dm.get('model_name') if dm else '')
                                            url = _lib_url(entry, face)
                                            bg = (f"background:url('{url}')"
                                                  ' center/cover no-repeat,'
                                                  ' var(--accent)'
                                                  if url else
                                                  'background:var(--accent)')
                                        name = o.get('hostname') or f"#{o['device_id']}"
                                        model_txt = ' '.join(
                                            str((dm or {}).get(k) or '')
                                            for k in ('brand', 'model_name')
                                        ).strip()
                                        # racked BLOCK: exactly h U tall (U_PX
                                        # per U), data-rack-h drives the drag
                                        # footprint highlight
                                        with ui.element('div').classes('w-full') \
                                                .props(f'data-rack-h="{h}" '
                                                       f'data-u-start="{o["start"]}" '
                                                       f'data-u-end="{o["end"]}"') \
                                                .style(f'{bg};border:1px solid var(--border);'
                                                       f'box-sizing:border-box;'
                                                       f'height:{h * U_PX}px;'
                                                       'overflow:hidden') \
                                                as block:
                                            # NetBox-style: ONE line per U —
                                            # only the device NAME in the
                                            # block, vertically centered; the
                                            # U range is read on the central
                                            # U gutter and stays in the tooltip.
                                            ui.label(name).classes('text-xs') \
                                                .style(_TAG
                                                       + f';line-height:'
                                                         f'{h * U_PX - 2}px;')
                                            # tooltip line 1 = name + U range,
                                            # line 2 = model (brand + model name)
                                            tip = Tooltip()
                                            tip.props['target'] = f'#{block.html_id}'
                                            with tip:
                                                with ui.column().classes('gap-0 p-0'):
                                                    ui.label(f"{name} · "
                                                             f"U{o['start']}-U{o['end']}")
                                                    if model_txt:
                                                        ui.label(model_txt) \
                                                            .classes('text-xs')
                                        if admin:
                                            block.props('draggable') \
                                                .style('cursor:grab;user-select:none')
                                            block.on('dragstart',
                                                     lambda _o=o: dragged.update(
                                                         id=_o['device_id'],
                                                         height=_o['end']
                                                                - _o['start'] + 1,
                                                         racked=True))
                                        u -= h
                                    else:
                                        # free SLOT: exactly ONE U tall
                                        slot = ui.element('div') \
                                            .classes('w-full rack-u-slot') \
                                            .props(f'data-u="{u}"') \
                                            .style('background:var(--faint);'
                                                   f'box-sizing:border-box;'
                                                   f'height:{U_PX}px;'
                                                   'border:1px dashed var(--border)') \
                                            .tooltip(t('dcim.u.free').format(u=u))
                                        if admin:
                                            slot.on('dragover.prevent',
                                                    lambda: None)
                                            slot.on('drop',
                                                    lambda _u=u: _drop(_u))
                                        u -= 1
                            # U-number GUTTER, rendered ONCE between the
                            # front and rear elevations (not on each face):
                            # one cell per U, same U_PX height, so each number
                            # lines up with its slot (destination of a drag).
                            if face == 'front':
                                with ui.column().classes(
                                        'gap-0 p-0 rack-u-gutter') \
                                        .style('width:24px;flex:none;'):
                                    for gu in range(u_size, 0, -1):
                                        ui.label(str(gu)) \
                                            .classes('text-xs text-muted') \
                                            .style(f'height:{U_PX}px;'
                                                   f'line-height:{U_PX}px;'
                                                   'text-align:right;width:100%;'
                                                   'box-sizing:border-box;')

                with ui.column().classes('gap-2 min-w-[190px]'):
                    used = sum(o['end'] - o['start'] + 1
                               for o in occ['occupied'])
                    ui.label(t('dcim.occupancy').format(used=used, total=u_size))
                    ui.label(t('dcim.col.status') + ': ' + rack['status']) \
                        .classes('text-xs text-muted')

                    # Rack model photos (front/rear) when uploaded.
                    ratts = _fetch('/dcim/attachments', params={
                        'entity_type': 'rack_model',
                        'entity_id': rack.get('rack_model_id')})
                    rm = next((x for x in rack_models or []
                               if x['id'] == rack.get('rack_model_id')), None)
                    for face in ('front', 'rear'):
                        aid = next((a['id'] for a in ratts
                                    if a['kind'] == f'image_{face}'), None)
                        url = (f'/dcim-attachment/{aid}?inline=1' if aid
                               else _lib_url(_lib_match(
                                   'rack', rm.get('brand') if rm else '',
                                   rm.get('model_name') if rm else ''), face))
                        if url:
                            ui.label(t(f'dcim.face.{face}')).classes('text-xs text-muted')
                            ui.image(url) \
                                .style('max-width:180px;max-height:110px;'
                                       'object-fit:contain')

                    ui.element('div').classes('divider my-1')
                    # AVAILABLE-HARDWARE CATALOG (the STOCK zone): each
                    # chip carries the model + height and can be DRAGGED
                    # onto a free U, or CLICKED to land on the first U
                    # slot that fits its height. The zone itself is a
                    # DROP TARGET for unracking: drag a racked block here
                    # to send the device back to stock.
                    ui.input(placeholder=t('dcim.rack.stock_search')) \
                        .classes('w-full stock-search') \
                        .props('dense outlined clearable')
                    ui.label(t('dcim.drag.stock')).classes('text-xs text-muted')
                    stock_box = ui.element('div') \
                        .classes('w-full stock-drop-zone stock-drop-target') \
                        .style('border:1px dashed var(--border);'
                               'border-radius:4px;padding:3px;min-height:32px;'
                               'display:flex;flex-direction:column;gap:2px')
                    if admin:
                        stock_box.on('dragover.prevent', lambda: None)
                        stock_box.on('drop', lambda: _unrack())
                    with stock_box:
                        def _assign_to_free(d: dict) -> None:
                            h = heights.get(d.get('device_model_id'), 1)
                            free = next((u for u in range(1, u_size + 1)
                                         if u + h - 1 <= u_size
                                         and all(u + k not in cover
                                                 for k in range(h))), None)
                            if free is None:
                                notify(t('dcim.rack.no_free_u')
                                       .format(h=h), type='warning')
                                return
                            if _call('patch', f"/dcim/devices/{d['id']}",
                                     json={'rack_id': rack['id'],
                                           'rack_position_start': free,
                                           'status': 'active'}):
                                notify(t('dcim.saved'), type='positive')
                                elevation.refresh()

                        def _chip(d: dict) -> None:
                            # One available device: model + height, DRAGGABLE
                            # onto a free U or CLICKED to land on the first
                            # free U that fits.
                            label = d.get('hostname') or d.get('serial') \
                                or f"#{d['id']}"
                            dm = next((x for x in device_models or []
                                       if x['id'] == d.get('device_model_id')),
                                      {})
                            # searchable text for the stock-zone filter
                            hay = ' '.join(
                                str(d.get(k) or '') for k in
                                ('hostname', 'serial', 'brand', 'model_name')
                            ).lower()
                            chip = ui.element('div').classes('w-full') \
                                .props(f'data-search={json.dumps(hay)}') \
                                .style('border:1px solid var(--border);'
                                       'padding:2px 6px;'
                                       'background:var(--accent);'
                                       'cursor:grab') \
                                .tooltip(t('dcim.drag.stock_hint'))
                            with chip:
                                with ui.row().classes(
                                        'w-full items-center justify-between no-wrap'):
                                    ui.label(label).classes('text-xs') \
                                        .style(_TAG)
                                    ui.label(f"{heights.get(d.get('device_model_id'), 1)}U") \
                                        .classes('text-xs') \
                                        .style(_TAG)
                                if dm:
                                    ui.label(f"{dm.get('brand', '')} "
                                             f"{dm.get('model_name', '')}") \
                                        .classes('text-xs') \
                                        .style(_TAG)
                            if admin:
                                chip.props('draggable') \
                                    .props(f'data-rack-h='
                                           f'"{heights.get(d.get("device_model_id"), 1)}"') \
                                    .style('user-select:none')
                                chip.on('dragstart', lambda _d=d: dragged.update(
                                    id=_d['id'],
                                    height=heights.get(_d.get('device_model_id'), 1),
                                    racked=False))
                                chip.on('click', lambda _d=d: _assign_to_free(_d))

                        def _group(name: str, n: int, devs: list,
                                   icon: str = 'inventory_2',
                                   tint: str | None = None,
                                   drop: str | None = None) -> None:
                            # One stock group: header (icon + stock NAME +
                            # device count) then the device chips. A soft
                            # pastel TINT behind the whole group tells the
                            # stock groups apart at a glance (own-room stocks
                            # green, other same-site stocks blue, loose
                            # spares amber).
                            def body() -> None:
                                with ui.row().classes(
                                        'w-full items-center gap-1 mt-1'):
                                    ui.icon(icon, size='0.85rem') \
                                        .style('color:#16a34a;flex:none;')
                                    ui.label(name).classes('text-xs') \
                                        .style('font-weight:600;'
                                               'overflow:hidden;'
                                               'text-overflow:ellipsis;'
                                               'white-space:nowrap;')
                                    ui.label(t('dcim.stock.count').format(n=n)) \
                                        .classes('text-xs text-muted')
                                with ui.column().classes('w-full gap-1'):
                                    for d in devs:
                                        _chip(d)
                            if tint:
                                wrap = ui.column().classes('w-full gap-1 stock-group') \
                                    .style(f'background:{tint};'
                                           'border-radius:6px;'
                                           'padding:2px 5px;')
                            else:
                                wrap = ui.column().classes('w-full gap-1 stock-group')
                            with wrap:
                                body()
                            if admin and drop is not None:
                                # this stock group is a DROP TARGET: green
                                # highlight while dragging (see the delegated
                                # dragover listener), drop = unrack/move here
                                wrap.classes('stock-drop-target') \
                                    .props(f'data-stock="{drop}"')
                                wrap.on('dragover.prevent', lambda: None)
                                wrap.on('drop',
                                        lambda _s=drop: _drop_to_stock(_s))

                        if not room_stocks and not other_stocks and not loose:
                            ui.label(t('dcim.drag.stock_empty')) \
                                .classes('text-xs text-muted')
                        # 1) the stocks of the rack's OWN room, expanded
                        for st in room_stocks:
                            _group(st['name'], st.get('device_count', 0),
                                   by_stock.get(st['id'], []),
                                   tint='rgba(34,197,94,.10)',
                                   drop=str(st['id']))
                        # 2) the OTHER stocks of the same site, COLLAPSED
                        if other_stocks:
                            exp_other = ui.expansion(
                                    t('dcim.rack.stock.other').format(
                                        n=len(other_stocks)),
                                    icon='inventory_2',
                                    value=other_open['v']) \
                                    .classes('w-full stock-other-group') \
                                    .props('dense') \
                                    .style('font-size:11px;'
                                           'background:rgba(59,130,246,.08);'
                                           'border-radius:6px;')
                            exp_other.on_value_change(
                                lambda e: other_open.__setitem__(
                                    'v', bool(e.value)))
                            with exp_other:
                                for st in other_stocks:
                                    _group(st['name'],
                                           st.get('device_count', 0),
                                           by_stock.get(st['id'], []),
                                           drop=str(st['id']))
                        # 3) the loose spares (no stock) — grouped by device
                        #    CATEGORY as foldable sub-groups (default-open),
                        #    same classification as the stock view's loose
                        #    tree. Chips stay draggable onto a free U.
                        def _loose_cats(loose: list) -> None:
                            by_cat: dict = {}
                            for d in loose:
                                by_cat.setdefault(d.get('category') or 'other',
                                                  []).append(d)
                            order = [c for c in _CATEGORIES if c in by_cat] \
                                + sorted(c for c in by_cat
                                         if c not in _CATEGORIES)
                            for cat in order:
                                cat_key, cat_icon = _CATEGORIES.get(
                                    cat, ('dcim.cat.other', 'widgets'))
                                items = sorted(by_cat[cat], key=lambda d: (
                                    d.get('hostname') or d.get('serial')
                                    or ''))
                                with ui.expansion(
                                        f"{t(cat_key)} ({len(items)})",
                                        icon=cat_icon, value=True) \
                                        .classes('w-full stock-cat-group') \
                                        .props('dense') \
                                        .style('font-size:11px;'):
                                    for d in items:
                                        _chip(d)

                        if admin or loose:
                            # pastel amber behind the loose header AND its
                            # category sub-groups; always rendered for
                            # admins so there is always an "empty stock"
                            # (loose) DROP AREA, even when nothing is loose
                            with ui.column().classes('w-full gap-1') \
                                    .style(f'background:{LOOSE_ZONE_TINT};'
                                           'border-radius:6px;'
                                           'padding:2px 5px;') as loose_wrap:
                                _group(t('dcim.stock.group.loose'), len(loose),
                                       [], icon='category')
                                if loose:
                                    _loose_cats(loose)
                                elif admin:
                                    ui.label(t('dcim.drag.stock_loose_hint')) \
                                        .classes('text-xs text-muted')
                            if admin:
                                loose_wrap.classes('stock-drop-target') \
                                    .props('data-stock="loose"')
                                loose_wrap.on('dragover.prevent',
                                              lambda: None)
                                loose_wrap.on(
                                    'drop', lambda: _drop_to_stock('loose'))

        elevation()
        if admin:
            ui.label(t('dcim.drag.hint')).classes('text-xs text-muted')
        with ui.row().classes('justify-end gap-2 w-full'):
            ui.button(t('common.close'), on_click=dialog.close) \
                .props('no-caps').classes('button button-secondary')
    dialog.open()


def _rack_dialog(rack: dict) -> None:
    """Rack edit form (admin) — the visual map lives in _rack_visual."""
    dlg = EditDialog(t('dcim.rack.edit') + ' — ' + rack['name'])
    name = dlg.text(t('dcim.col.name'), rack['name'], required=True)
    status = dlg.select(
        t('dcim.col.status'),
        ['active', 'reserved', 'decommissioned', 'zrr'],
        rack['status'])
    owner = dlg.select(
        t('dcim.col.owner'),
        {'operator': t('dcim.owner.operator'),
         'tenant': t('dcim.owner.tenant')},
        rack.get('owner_type', 'operator'))
    tenant_id = dlg.number(t('dcim.col.tenant_id'),
                           rack.get('owner_tenant_id'))
    cost = dlg.number(t('dcim.col.cost'),
                      rack.get('acquisition_cost'))
    # SPATIAL properties (position, front-face rotation) are NOT in the
    # form: the plan owns them with an immediate save (drag, nudge
    # arrows, double-click to rotate) — one rule, no dual semantics.

    def _save():
        payload = {'name': name.value,
                   'status': status.value,
                   'owner_type': owner.value,
                   'owner_tenant_id': int(tenant_id.value)
                   if owner.value == 'tenant' else None,
                   'acquisition_cost': cost.value}
        if _call('patch', f"/dcim/racks/{rack['id']}", json=payload):
            dlg.close()
            notify(t('dcim.saved'), type='positive')
            push_edit('patch', f"/dcim/racks/{rack['id']}", {
                'name': rack['name'], 'status': rack['status'],
                'owner_type': rack.get('owner_type', 'operator'),
                'owner_tenant_id': rack.get('owner_tenant_id'),
                'acquisition_cost': rack.get('acquisition_cost')})

    dlg.track(name, status, owner, tenant_id, cost)
    dlg.footer(_save)
    dlg.open()


def _add_rack_dialog(_site_label, cache, state,
                     coords: tuple | None = None) -> None:
    rooms = _fetch_cached(cache, '/dcim/rooms')
    rack_models = _fetch_cached(cache, '/dcim/rack-models')
    dlg = EditDialog(t('dcim.rack.add'))
    room = dlg.select(
        t('dcim.select.room'),
        {r['id']: f"{_site_label(r['site_id'])} › {r['name']}"
         for r in rooms},
        state.get('filter_room'), required=True)
    model = dlg.select(
        t('dcim.select.rack_model'),
        {m['id']: f"{m['brand']} {m['model_name']} ({m['u_size']}U)"
         for m in rack_models}, required=True)
    name = dlg.text(t('dcim.col.name'), required=True)
    status = dlg.select(t('dcim.col.status'),
                        ['active', 'reserved', 'zrr'], 'active')
    owner = dlg.select(
        t('dcim.col.owner'),
        {'operator': t('dcim.owner.operator'),
         'tenant': t('dcim.owner.tenant')}, 'operator')
    tenant_id = dlg.number(t('dcim.col.tenant_id'))
    cost = dlg.number(t('dcim.col.cost'))
    # Plan position (meters): prefilled by the room plan RIGHT-CLICK
    # (the clicked spot); the backend validates bounds/overlap.
    x_m = dlg.number(t('dcim.col.x_m'),
                     coords[0] if coords else None, min=0, step=0.01)
    y_m = dlg.number(t('dcim.col.y_m'),
                     coords[1] if coords else None, min=0, step=0.01)

    def _auto_place(room_id: int, model_id: int) -> tuple | None:
        """First free position (meters) for a rack created WITHOUT coords
        (the "Add a rack" button flow — the plan RIGHT-CLICK prefills
        them). Scans the room top-left to bottom-right in 10 cm steps;
        racks that merely TOUCH stay legal (the backend allows them),
        so a small epsilon keeps float noise from reading as overlap.
        None = no dimensioned room or no free spot: the rack stays
        unplaced (the plan's chips band carries it)."""
        rm = next((r for r in rooms if r['id'] == room_id), None)
        if rm is None or not (rm.get('width_m') and rm.get('length_m')):
            return None
        W, L = float(rm['width_m']), float(rm['length_m'])
        mm = next((m for m in rack_models if m['id'] == model_id), {})
        fw = (mm.get('width_mm') or 600) / 1000.0
        fd = (mm.get('depth_mm') or 1000) / 1000.0
        boxes = []
        for r in _fetch_cached(cache, '/dcim/racks'):
            if r['room_id'] != room_id or r.get('x_m') is None \
                    or r.get('y_m') is None:
                continue
            m2 = next((m for m in rack_models if m['id'] == r['rack_model_id']),
                       {})
            ow = (m2.get('width_mm') or 600) / 1000.0
            od = (m2.get('depth_mm') or 1000) / 1000.0
            if (r.get('rotation') or 0) in (90, 270):
                ow, od = od, ow
            boxes.append((float(r['x_m']), float(r['y_m']), ow, od))

        def _hits(x: float, y: float) -> bool:
            for bx, by, bw, bd in boxes:
                if (x < bx + bw - 1e-6 and x + fw > bx + 1e-6) \
                        and (y < by + bd - 1e-6 and y + fd > by + 1e-6):
                    return True
            return False

        step = 0.1
        y = 0.0
        while y + fd <= L + 1e-6:
            x = 0.0
            while x + fw <= W + 1e-6:
                if not _hits(x, y):
                    return round(x, 2), round(y, 2)
                x += step
            y += step
        return None

    def _save():
        # Empty position = AUTO-PLACE (first free spot) instead of an
        # invisible unplaced rack — only the plan right-click (coords)
        # or an explicit x/y entry pin the exact position.
        px, py = x_m.value, y_m.value
        if px is None and py is None:
            spot = _auto_place(room.value, model.value)
            if spot:
                px, py = spot
        payload = {'room_id': room.value, 'rack_model_id': model.value,
                   'name': name.value,
                   'status': status.value, 'owner_type': owner.value,
                   'owner_tenant_id': int(tenant_id.value)
                   if owner.value == 'tenant' else None,
                   'acquisition_cost': cost.value,
                   'x_m': px, 'y_m': py}
        created = _write('post', '/dcim/racks', json=payload)
        if created:
            dlg.close()
            notify(t('dcim.saved'), type='positive')
            # undo of an ADD = delete the fresh rack (soft delete, so it
            # stays restorable); the stack lives in storage.user (undo.py)
            push_remove(f"/dcim/racks/{created['id']}")

    dlg.track(room, model, name, status, owner, tenant_id,
              cost, x_m, y_m)
    dlg.footer(_save, save_label=t('common.create'))
    dlg.open()

