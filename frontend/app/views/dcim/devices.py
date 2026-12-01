"""DCIM devices sub-page (filterable table + dialogs)."""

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

from views.dcim.common import (  # noqa: F401
    POLL_SECONDS, _MOVE_TOAST_ID, _SECTION_TITLES,
    _act, _api_error_toast, _badge, _call, _fetch,
    _fetch_cached,
    _is_admin, _owner_cell,  _write,
)
from views.dcim.undo import push_edit, push_remove, push_restore

# Multi-sort header cell. Quasar 2.18's QTable has NO native multi-column
# sort (sortBy is a single string) — so columns are NOT 'sortable' and the
# rows are sorted Python-side instead. This slot renders a clickable header:
# plain click cycles asc -> desc -> off on a single level, SHIFT+click
# appends/adjusts an extra level without touching the others. The active
# sort state is injected into each column def (sort_rank / sort_desc) so the
# slot can show the arrow + priority number.
_HEADER_SORT_SLOT = '''
    <q-th :props="props" class="cursor-pointer select-none"
          @click="$parent.$emit('sort', {col: props.col.field, shift: $event.shiftKey})">
        {{ props.col.label }}
        <q-icon v-if="props.col.sort_rank"
                :name="props.col.sort_desc ? 'arrow_downward' : 'arrow_upward'"
                size="0.9rem" class="q-ml-xs"></q-icon>
        <span v-if="props.col.sort_rank"
              class="text-xs text-muted q-ml-xs">{{ props.col.sort_rank }}</span>
        <q-tooltip>__HINT__</q-tooltip>
    </q-th>
'''

# ================================================================ devices
def devices_tab(_attachments_dialog, _dialog_scope, admin, cache,
                refreshers, state) -> None:
    async def _delete_device(e) -> None:
        d = e.args['device']
        label = d.get('hostname') or d.get('serial') or f"#{d['id']}"
        with _dialog_scope():
            ok = await confirm_dialog(
                t('dcim.device.delete_confirm').format(name=label),
                title=t('dcim.delete'), danger=True)
        if not ok:
            return
        if _call('delete', f"/dcim/devices/{d['id']}"):
            push_restore('device', d['id'])  # soft delete: undo = restore
            notify(t('dcim.device.deleted'), type='positive')

    def _device_dialog(d: dict | None) -> None:
        dlg = EditDialog(t('dcim.device.edit') if d else t('dcim.device.add'))
        # The full model catalog (~900 rows after a devicetype-library
        # import) is only needed when this dialog opens — fetch it lazily
        # instead of loading it on every page render.
        model = dlg.select(
            t('dcim.col.model'),
            {m['id']: f"{m['brand']} {m['model_name']} ({m.get('height_u', 1)}U)"
             for m in _fetch_cached(cache, '/dcim/device-models') or []},
            d['device_model_id'] if d else None, required=True)
        if d:  # the model defines the height: no moving between models
            model.props('disable=True')
        hostname = dlg.text(t('dcim.col.hostname'),
                            d.get('hostname') if d else '', required=True)
        serial = dlg.text(t('dcim.col.serial'),
                          d.get('serial') if d else '')
        racks = _fetch_cached(cache, '/dcim/racks')
        rack = dlg.select(
            t('dcim.col.rack'),
            {**{r['id']: r['name'] for r in racks},
             None: t('dcim.not_racked')},
            d.get('rack_id') if d else None)
        pos = dlg.number(t('dcim.col.u_start'),
                         d.get('rack_position_start') if d else None,
                         min=1)
        # Named stocks (a device lives EITHER racked OR in a stock —
        # picking one clears the other; the backend enforces the
        # same-site rule when racking from a stock).
        rooms = _fetch_cached(cache, '/dcim/rooms') or []
        room_name = {r['id']: r['name'] for r in rooms}
        stocks = _fetch_cached(cache, '/dcim/stocks') or []
        stock = dlg.select(
            t('dcim.col.stock'),
            {**{s['id']: f"{room_name.get(s['room_id'], '?')} › {s['name']}"
                for s in stocks},
             None: t('dcim.stock.none')},
            d.get('stock_id') if d else None)
        rack.on_value_change(
            lambda e: stock.set_value(None) if e.value else None)
        stock.on_value_change(
            lambda e: rack.set_value(None) if e.value else None)
        status = dlg.select(
            t('dcim.col.status'),
            ['active', 'stock', 'maintenance', 'decommissioned'],
            d['status'] if d else 'active')
        # Power mounting (PDU phase): which face of the rack, which rear
        # side for 0U vertical PDUs, and which feed the PDU inlet uses.
        face = dlg.select(
            t('dcim.col.face'),
            {'front': t('dcim.face.front_v'), 'rear': t('dcim.face.rear_v')},
            (d.get('face') or 'front') if d else 'front')
        side = dlg.select(
            t('dcim.col.side'),
            {'': '', 'left': t('dcim.side.left'), 'right': t('dcim.side.right')},
            (d.get('side') or '') if d else '')
        feed = dlg.select(
            t('dcim.col.feed'),
            {'': '', 'A': t('dcim.feed.A'), 'B': t('dcim.feed.B')},
            (d.get('feed') or '') if d else '')
        owner = dlg.select(
            t('dcim.col.owner'),
            {'operator': t('dcim.owner.operator'),
             'tenant': t('dcim.owner.tenant')},
            d['owner_type'] if d else 'operator')
        tenant_id = dlg.number(t('dcim.col.tenant_id'),
                               d.get('owner_tenant_id') if d else None)
        cost = dlg.number(t('dcim.col.cost'),
                          d.get('acquisition_cost') if d else None)
        max_power = dlg.number(t('dcim.col.max_power_w'),
                               d.get('max_power_w') if d else None,
                               min=0, step=50)

        def _save():
            payload = {
                'hostname': hostname.value or None,
                'serial': serial.value or None,
                'rack_id': rack.value,
                'rack_position_start': int(pos.value)
                if rack.value and pos.value else None,
                'stock_id': stock.value if not rack.value else None,
                'status': status.value,
                'owner_type': owner.value,
                'owner_tenant_id': int(tenant_id.value)
                if owner.value == 'tenant' else None,
                'acquisition_cost': cost.value,
                'face': face.value or 'front',
                'side': side.value or None,
                'feed': feed.value or None,
                'max_power_w': max_power.value,
            }
            if d:
                ok = _call('patch', f"/dcim/devices/{d['id']}", json=payload)
                if ok:
                    push_edit('patch', f"/dcim/devices/{d['id']}", {
                        'hostname': d.get('hostname'), 'serial': d.get('serial'),
                        'rack_id': d.get('rack_id'),
                        'rack_position_start': d.get('rack_position_start'),
                        'stock_id': d.get('stock_id'), 'status': d['status'],
                        'owner_type': d['owner_type'],
                        'owner_tenant_id': d.get('owner_tenant_id'),
                        'acquisition_cost': d.get('acquisition_cost'),
                        'face': d.get('face') or 'front',
                        'side': d.get('side'), 'feed': d.get('feed'),
                        'max_power_w': d.get('max_power_w')})
            else:
                payload['device_model_id'] = model.value
                created = _write('post', '/dcim/devices', json=payload)
                ok = created is not None
                if ok:
                    push_remove(f"/dcim/devices/{created['id']}")
            if ok:
                dlg.close()
                notify(t('dcim.saved'), type='positive')

        dlg.track(model, hostname, serial, rack, pos, stock, status,
                  face, side, feed, owner, tenant_id, cost, max_power)
        dlg.footer(_save,
                   save_label=None if d else t('common.create'))
        dlg.open()

    def _on_sort(e) -> None:
        """Multi-sort levels kept in state['device_sort'] (priority order).
        Plain click = single level cycling asc -> desc -> off;
        Shift+click = add/adjust one level, leaving the others untouched."""
        field = e.args['col']
        shift = bool(e.args.get('shift'))
        lst = state.setdefault('device_sort', [])
        cur = next((s for s in lst if s['by'] == field), None)
        if shift:
            if cur is None:
                lst.append({'by': field, 'desc': False})
            elif cur['desc']:
                lst.remove(cur)
            else:
                cur['desc'] = True
        elif len(lst) == 1 and lst[0]['by'] == field:
            if lst[0]['desc']:
                lst.clear()
            else:
                lst[0]['desc'] = True
        else:
            lst[:] = [{'by': field, 'desc': False}]
        devices_table.refresh()

    @ui.refreshable
    def devices_table() -> None:
        devices = _fetch_cached(cache, '/dcim/devices')
        racks = _fetch_cached(cache, '/dcim/racks')
        rack_name = {r['id']: r['name'] for r in racks}
        rack_room = {r['id']: r['room_id'] for r in racks}
        stocks = _fetch_cached(cache, '/dcim/stocks') or []
        stock_name = {s['id']: s['name'] for s in stocks}
        stock_room = {s['id']: s['room_id'] for s in stocks}
        # Site/room columns: a device is located either through its rack
        # (rack -> room -> site) or through its stock (stock -> room -> site).
        rooms = _fetch_cached(cache, '/dcim/rooms') or []
        room_name = {r['id']: r['name'] for r in rooms}
        room_site = {r['id']: r['site_id'] for r in rooms}
        sites = _fetch_cached(cache, '/dcim/sites') or []
        site_name = {s['id']: s['name'] for s in sites}

        with ui.row().classes('items-center gap-2 mb-2 flex-wrap'):
            search = ui_kit.input(t('dcim.search.hostname'),
                              value=state['search_device']) \
                .props('dense outlined').classes('min-w-[200px]')
            search.on('change', lambda: (state.update(search_device=search.value),
                                        devices_table.refresh()))
            status = ui_kit.select(
                {None: t('dcim.all'),
                 **{s: s for s in
                    ('active', 'stock', 'maintenance', 'decommissioned')}},
                value=state['filter_status'], label=t('dcim.col.status')) \
                .classes('min-w-[150px]')
            status.on_value_change(lambda e: (state.update(filter_status=e.value),
                                              devices_table.refresh()))
            owner = ui_kit.select(
                {None: t('dcim.all'),
                 'operator': t('dcim.owner.operator'),
                 'tenant': t('dcim.owner.tenant')},
                value=state['filter_owner'], label=t('dcim.col.owner')) \
                .classes('min-w-[150px]')
            owner.on_value_change(lambda e: (state.update(filter_owner=e.value),
                                             devices_table.refresh()))
            if admin:
                ui_kit.button(t('dcim.device.add'), icon='add',
                          on_click=lambda: _device_dialog(None)) \
                    .props('no-caps').classes('button button-primary')

        def _visible(d):
            if state['search_device'] and state['search_device'].lower() \
                    not in (d.get('hostname') or '').lower():
                return False
            if state['filter_status'] and d['status'] != state['filter_status']:
                return False
            if state['filter_owner'] and d['owner_type'] != state['filter_owner']:
                return False
            return True

        device_rows = []
        for d in devices:
            if not _visible(d):
                continue
            # brand/model_name/category are denormalized on DeviceOut (the
            # backend selectinloads device_model) — no catalog fetch needed.
            cat_key, cat_icon = _CATEGORIES.get(
                d.get('category'), ('dcim.cat.other', 'widgets'))
            label = d.get('hostname') or d.get('serial') or f"#{d['id']}"
            room_id = None
            if d.get('rack_id'):
                room_id = rack_room.get(d['rack_id'])
            elif d.get('stock_id'):
                room_id = stock_room.get(d['stock_id'])
            site_id = room_site.get(room_id) if room_id is not None else None
            device_rows.append({
                'id': d['id'], 'device': d,
                'hostname': label,
                'model': f"{d.get('brand') or '?'} {d.get('model_name') or '?'}",
                'category': t(cat_key), 'cat_icon': cat_icon,
                'serial': d.get('serial') or '—',
                'site': site_name.get(site_id) or '—',
                'room': room_name.get(room_id) or '—',
                'rack': rack_name.get(d.get('rack_id')) or t('dcim.not_racked'),
                'stock': stock_name.get(d.get('stock_id')) or '—',
                # u_sort drives the (numeric) column sort; the pretty text
                # "12 (+2U)" is rendered by the body-cell-u slot.
                'u_sort': d.get('rack_position_start')
                          if d.get('rack_id') else None,
                'u': f"{d.get('rack_position_start')} (+{d.get('height_u', 1)}U)"
                     if d.get('rack_id') else '—',
                'owner': t('dcim.owner.operator') if d['owner_type'] == 'operator'
                         else t('dcim.owner.tenant') +
                              (f" #{d['owner_tenant_id']}"
                               if d.get('owner_tenant_id') else ''),
                'status': d['status'],
                'actions': (
                    [_act('attach_file', 'files', 'info'),
                     _act('edit', 'edit'),
                     _act('delete', 'remove', 'negative')] if admin else
                    [_act('attach_file', 'files', 'info')]),
            })
        # Multi-sort (Quasar QTable has no native multi-sort): annotate each
        # column with its active sort level, then sort the rows Python-side —
        # stable passes from the LOWEST priority to the highest, blanks
        # always last in both directions.
        sort_list = state.get('device_sort') or []
        columns = [
            {'name': 'hostname', 'label': t('dcim.col.hostname'),
             'field': 'hostname', 'align': 'left'},
            {'name': 'model', 'label': t('dcim.col.model'), 'field': 'model',
             'align': 'left'},
            {'name': 'category', 'label': t('dcim.col.category'), 'field': 'category',
             'align': 'left'},
            {'name': 'serial', 'label': t('dcim.col.serial'), 'field': 'serial',
             'align': 'left'},
            {'name': 'site', 'label': t('dcim.col.site'), 'field': 'site',
             'align': 'left'},
            {'name': 'room', 'label': t('dcim.col.room'), 'field': 'room',
             'align': 'left'},
            {'name': 'rack', 'label': t('dcim.col.rack'), 'field': 'rack',
             'align': 'left'},
            {'name': 'stock', 'label': t('dcim.col.stock'), 'field': 'stock',
             'align': 'left'},
            # Sort on the numeric U start (field=u_sort); the cell slot
            # below renders the display text.
            {'name': 'u', 'label': t('dcim.col.u'), 'field': 'u_sort',
             'align': 'left'},
            {'name': 'owner', 'label': t('dcim.col.owner'), 'field': 'owner',
             'align': 'left'},
            {'name': 'status', 'label': t('dcim.col.status'), 'field': 'status',
             'align': 'left'},
            # Actions are icons, not data — no sort header.
            {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
        ]
        by_field = {c['field']: c for c in columns}
        for rank, s in enumerate(sort_list, 1):
            c = by_field.get(s['by'])
            if c is not None:
                c['sort_rank'] = rank
                c['sort_desc'] = bool(s['desc'])
        for s in reversed(sort_list):
            f, desc = s['by'], bool(s['desc'])
            valued = [r for r in device_rows if r.get(f) is not None]
            blanks = [r for r in device_rows if r.get(f) is None]
            valued.sort(key=lambda r: r[f], reverse=desc)
            device_rows = valued + blanks
        with ui_kit.table(
            columns=columns,
            rows=device_rows, row_key='id',
        ).classes('w-full dcim-table') as table:
            for c in columns:
                if c['name'] != 'actions':
                    table.add_slot(
                        f"header-cell-{c['name']}",
                        _HEADER_SORT_SLOT.replace('__HINT__', t('dcim.sort.hint')))
            table.on('sort', _on_sort)
            table.add_slot('body-cell-u', '''
                <q-td :props="props">{{ props.row.u }}</q-td>
            ''')
            table.add_slot('body-cell-status', '''
                <q-td :props="props">
                    <span class="badge" :class="{
                        'badge-success': props.row.status === 'active',
                        'badge-default': props.row.status === 'stock',
                        'badge-warning': props.row.status === 'maintenance',
                        'badge-info': props.row.status === 'reserved',
                    }[props.row.status] || 'badge-default'">
                        {{ props.row.status }}</span>
                </q-td>
            ''')
            table.add_slot('body-cell-category', '''
                <q-td :props="props">
                    <q-icon :name="props.row.cat_icon" size="1rem"
                            class="text-muted" style="vertical-align:-2px">
                        <q-tooltip>{{ props.row.category }}</q-tooltip>
                    </q-icon>
                    <span class="text-xs text-muted q-ml-xs">{{ props.row.category }}</span>
                </q-td>
            ''')
            table.add_slot('body-cell-actions', _ACTIONS_SLOT)
            table.on('files', lambda e: _attachments_dialog(
                'device', e.args['device']['id'], str(e.args['hostname'])))
            table.on('edit', lambda e: _device_dialog(e.args['device']))
            table.on('remove', _delete_device)

    refreshers['devices'] = devices_table.refresh
    devices_table()

