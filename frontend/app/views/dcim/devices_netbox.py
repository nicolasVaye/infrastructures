"""NetBox-style device list — visual comparison page (/dcim/devices-netbox).

Mimics NetBox's DCIM device list view (django-tables2 look & feel):
  - top bar: object count, bulk-selection actions, Add (admin) and Export (CSV);
  - table with a leading CHECKBOX column (bulk selection), a bold linked
    Name, a colored Status badge, then Tenant / Site / Location / Rack /
    Role(category) / Device type / Serial / Position(U) — sortable headers,
    SINGLE sort cycling asc <-> desc exactly like NetBox's UI (the multi-sort
    lives on /dcim/devices);
  - right-hand FILTERS panel (search + selects + Apply/Clear);
  - pagination footer: "Showing 1–50 of N", rows-per-page selector, prev/next.

Data is fetched whole and sliced locally (client-side pagination) — visually
equivalent to NetBox's server-side pagination, fine at this scale.
"""

from __future__ import annotations

import csv
import io

from nicegui import ui

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.notifications import notify
from services.i18n import t
from views._common import debug_timer, page_header, safe_auto_refresh
from views.dcim.common import POLL_SECONDS, _call, _fetch, _is_admin, _write
from views.dcim_assets import _CATEGORIES

_PER_PAGE_OPTIONS = [25, 50, 100, 250, 500]

# Sortable header cell (NetBox single-sort: click toggles asc/desc).
_HEADER_SORT_SLOT = '''
    <q-th :props="props" class="cursor-pointer select-none"
          @click="$parent.$emit('nb-sort', props.col.field)">
        {{ props.col.label }}
        <q-icon v-if="props.col.sorted"
                :name="props.col.sort_desc ? 'arrow_downward' : 'arrow_upward'"
                size="0.9rem" class="q-ml-xs"></q-icon>
    </q-th>
'''

_HEADER_SEL_SLOT = '''
    <q-th :props="props" auto-width>
        <q-checkbox :model-value="props.col.all_selected"
                    @update:model-value="$parent.$emit('nb-sel-all', $event)"/>
    </q-th>
'''

_BODY_SEL_SLOT = '''
    <q-td :props="props" auto-width>
        <q-checkbox :model-value="props.row.selected"
                    @update:model-value="$parent.$emit('nb-sel', {id: props.row.id, on: $event})"/>
    </q-td>
'''

_BODY_NAME_SLOT = '''
    <q-td :props="props">
        <q-icon :name="props.row.cat_icon" size="1rem"
                class="text-muted q-mr-xs" style="vertical-align:-2px"/>
        <span class="text-weight-bold text-primary">{{ props.row.hostname }}</span>
    </q-td>
'''

_BODY_STATUS_SLOT = '''
    <q-td :props="props">
        <span class="badge" :class="{
            'badge-success': props.row.status_raw === 'active',
            'badge-default': props.row.status_raw === 'stock',
            'badge-warning': props.row.status_raw === 'maintenance',
            'badge-negative': props.row.status_raw === 'decommissioned',
        }[props.row.status_raw] || 'badge-default'">{{ props.row.status }}</span>
    </q-td>
'''


def _rows_csv(rows: list[dict]) -> bytes:
    """CSV export (utf-8-sig so Excel opens it with accents intact)."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=';')
    w.writerow(['hostname', 'serial', 'status', 'owner_type', 'owner_tenant_id',
                'site', 'room', 'rack', 'u_start', 'category', 'brand',
                'model', 'acquisition_cost'])
    for r in rows:
        d = r['device']
        w.writerow([r['hostname'], d.get('serial') or '', d['status'],
                    d['owner_type'], d.get('owner_tenant_id') or '',
                    r['site'], r['room'], r['rack'],
                    d.get('rack_position_start') or '', r['category'],
                    d.get('brand') or '', d.get('model_name') or '',
                    d.get('acquisition_cost') or ''])
    return out.getvalue().encode('utf-8-sig')


def content() -> None:
    admin = _is_admin()
    state = {
        'q': '',
        'f_site': None, 'f_room': None, 'f_rack': None,
        'f_status': None, 'f_cat': None, 'f_owner': None,
        'sort': {'by': 'hostname', 'desc': False},
        'page': 1, 'per_page': 50,
        'selected': set(),
    }

    page_header(t('nav.dcim_devices'), t('nb.subtitle'))

    # -- data ---------------------------------------------------------------
    devices = _fetch('/dcim/devices') or []
    racks = _fetch('/dcim/racks') or []
    rooms = _fetch('/dcim/rooms') or []
    sites = _fetch('/dcim/sites') or []
    stocks = _fetch('/dcim/stocks') or []
    rack_name = {r['id']: r['name'] for r in racks}
    rack_room = {r['id']: r['room_id'] for r in racks}
    stock_room = {s['id']: s['room_id'] for s in stocks}
    room_name = {r['id']: r['name'] for r in rooms}
    room_site = {r['id']: r['site_id'] for r in rooms}
    site_name = {s['id']: s['name'] for s in sites}

    def _row(d: dict) -> dict:
        room_id = None
        if d.get('rack_id'):
            room_id = rack_room.get(d['rack_id'])
        elif d.get('stock_id'):
            room_id = stock_room.get(d['stock_id'])
        site_id = room_site.get(room_id) if room_id is not None else None
        cat_key, cat_icon = _CATEGORIES.get(
            d.get('category'), ('dcim.cat.other', 'widgets'))
        return {
            'id': d['id'], 'device': d,
            'selected': d['id'] in state['selected'],
            'hostname': d.get('hostname') or d.get('serial') or f"#{d['id']}",
            'cat_icon': cat_icon,
            'status_raw': d['status'], 'status': d['status'],
            'owner': (t('dcim.owner.operator') if d['owner_type'] == 'operator'
                      else t('dcim.owner.tenant')
                      + (f" #{d['owner_tenant_id']}" if d.get('owner_tenant_id') else '')),
            'site': site_name.get(site_id) or '—',
            'room': room_name.get(room_id) or '—',
            'rack': rack_name.get(d.get('rack_id')) or '—',
            'category': t(cat_key),
            'model': f"{d.get('brand') or '?'} {d.get('model_name') or '?'}",
            'serial': d.get('serial') or '—',
            'u': (f"{d.get('rack_position_start')} (+{d.get('height_u', 1)}U)"
                  if d.get('rack_id') else '—'),
            'u_sort': d.get('rack_position_start') if d.get('rack_id') else None,
        }

    def _filtered() -> list[dict]:
        rows = [_row(d) for d in devices]
        q = state['q'].strip().lower()
        if q:
            rows = [r for r in rows
                    if q in r['hostname'].lower() or q in r['serial'].lower()]
        if state['f_site'] is not None:
            rows = [r for r in rows if r['site'] == site_name.get(state['f_site'], '?')]
        if state['f_room'] is not None:
            rows = [r for r in rows if r['room'] == room_name.get(state['f_room'], '?')]
        if state['f_rack'] is not None:
            rows = [r for r in rows if r['rack'] == rack_name.get(state['f_rack'], '?')]
        if state['f_status']:
            rows = [r for r in rows if r['status_raw'] == state['f_status']]
        if state['f_cat']:
            rows = [r for r in rows if r['device'].get('category') == state['f_cat']]
        if state['f_owner']:
            rows = [r for r in rows if r['device']['owner_type'] == state['f_owner']]
        s = state['sort']
        f = s['by']
        valued = [r for r in rows if r.get(f) is not None]
        blanks = [r for r in rows if r.get(f) is None]
        valued.sort(key=lambda r: r[f], reverse=s['desc'])
        return valued + blanks

    def _refresh_all() -> None:
        topbar.refresh()
        table.refresh()
        pager.refresh()

    # -- add dialog (same payload as /dcim/devices) ---------------------------
    def _add_dialog() -> None:
        dlg = EditDialog(t('dcim.device.add'))
        models = _fetch('/dcim/device-models') or []
        model = dlg.select(
            t('dcim.col.model'),
            {m['id']: f"{m['brand']} {m['model_name']} ({m.get('height_u', 1)}U)"
             for m in models},
            None, required=True)
        hostname = dlg.text(t('dcim.col.hostname'), '', required=True)
        serial = dlg.text(t('dcim.col.serial'), '')
        rack = dlg.select(
            t('dcim.col.rack'),
            {**{r['id']: f"{room_name.get(rack_room.get(r['id']), '?')} › {r['name']}"
                for r in racks},
             None: t('dcim.not_racked')},
            None)
        status = dlg.select(t('dcim.col.status'),
                            ['active', 'stock', 'maintenance', 'decommissioned'],
                            'active')

        def _save():
            created = _write('post', '/dcim/devices', json={
                'device_model_id': model.value,
                'hostname': hostname.value or None,
                'serial': serial.value or None,
                'rack_id': rack.value,
                'status': status.value,
                'owner_type': 'operator',
            })
            if created is not None:
                dlg.close()
                notify(t('dcim.saved'), type='positive')
                _refresh_all()

        dlg.track(model, hostname, serial, rack, status)
        dlg.footer(_save, save_label=t('common.create'))
        dlg.open()

    # -- bulk delete ------------------------------------------------------------
    async def _delete_selected() -> None:
        ids = sorted(state['selected'])
        if not ids:
            return
        ok = await confirm_dialog(
            t('nb.delete_confirm').format(n=len(ids)),
            title=t('dcim.delete'), danger=True)
        if not ok:
            return
        for i in ids:
            _call('delete', f"/dcim/devices/{i}")
        state['selected'].clear()
        notify(t('dcim.device.deleted'), type='positive')
        _refresh_all()

    # -- export -----------------------------------------------------------------
    def _export(rows: list[dict]) -> None:
        ui.download(_rows_csv(rows), 'devices.csv', media_type='text/csv')

    # -- top bar ------------------------------------------------------------------
    @ui.refreshable
    def topbar() -> None:
        n = len(_filtered())
        with ui.row().classes('w-full items-center gap-2 mb-2'):
            ui.label(t('nb.count').format(n=n)).classes('text-lg text-weight-bold')
            ui.space()
            if state['selected']:
                ui.label(t('nb.selected').format(n=len(state['selected']))) \
                    .classes('badge badge-info')
                ui.button(t('nb.export'), icon='download',
                          on_click=lambda: _export(
                              [r for r in _filtered()
                               if r['id'] in state['selected']])) \
                    .props('outline no-caps')
                if admin:
                    ui.button(t('dcim.delete'), icon='delete', color='negative',
                              on_click=_delete_selected).props('outline no-caps')
            ui.button(t('nb.export'), icon='file_download',
                      on_click=lambda: _export(_filtered())).props('outline no-caps')
            if admin:
                ui.button(t('dcim.device.add'), icon='add',
                          on_click=lambda: _add_dialog()) \
                    .props('no-caps').classes('button button-primary')

    topbar()

    with ui.row().classes('w-full items-start gap-4 no-wrap'):
        # -- table (left) ------------------------------------------------------
        with ui.column().classes('flex-grow min-w-0'):
            def _on_sort(e) -> None:
                """NetBox single-sort: first click asc, then toggles desc/asc."""
                field = e.args
                s = state['sort']
                if s['by'] == field:
                    s['desc'] = not s['desc']
                else:
                    s.update(by=field, desc=False)
                state['page'] = 1
                _refresh_all()

            def _on_sel(e) -> None:
                if e.args['on']:
                    state['selected'].add(e.args['id'])
                else:
                    state['selected'].discard(e.args['id'])
                _refresh_all()

            def _on_sel_all(e) -> None:
                rows = _filtered()
                page_rows = rows[(state['page'] - 1) * state['per_page']:
                                 state['page'] * state['per_page']]
                if e.args:
                    state['selected'].update(r['id'] for r in page_rows)
                else:
                    for r in page_rows:
                        state['selected'].discard(r['id'])
                _refresh_all()

            @ui.refreshable
            def table() -> None:
                rows = _filtered()
                s = state['sort']
                columns = [
                    {'name': 'sel', 'label': '', 'field': 'id', 'align': 'left'},
                    {'name': 'hostname', 'label': t('dcim.col.hostname'),
                     'field': 'hostname', 'align': 'left'},
                    {'name': 'status', 'label': t('dcim.col.status'),
                     'field': 'status_raw', 'align': 'left'},
                    {'name': 'owner', 'label': t('dcim.col.owner'),
                     'field': 'owner', 'align': 'left'},
                    {'name': 'site', 'label': t('dcim.col.site'),
                     'field': 'site', 'align': 'left'},
                    {'name': 'room', 'label': t('dcim.col.room'),
                     'field': 'room', 'align': 'left'},
                    {'name': 'rack', 'label': t('dcim.col.rack'),
                     'field': 'rack', 'align': 'left'},
                    {'name': 'category', 'label': t('dcim.col.category'),
                     'field': 'category', 'align': 'left'},
                    {'name': 'model', 'label': t('dcim.col.model'),
                     'field': 'model', 'align': 'left'},
                    {'name': 'serial', 'label': t('dcim.col.serial'),
                     'field': 'serial', 'align': 'left'},
                    {'name': 'u', 'label': t('dcim.col.u'),
                     'field': 'u_sort', 'align': 'left'},
                ]
                by_field = {c['field']: c for c in columns}
                c = by_field.get(s['by'])
                if c is not None:
                    c['sorted'] = True
                    c['sort_desc'] = s['desc']
                page_rows = rows[(state['page'] - 1) * state['per_page']:
                                 state['page'] * state['per_page']]
                by_field['id']['all_selected'] = bool(page_rows) and all(
                    r['selected'] for r in page_rows)
                with ui.table(columns=columns, rows=page_rows, row_key='id',
                              pagination={'rowsPerPage': 0}) \
                        .classes('w-full dcim-table nb-table') as tbl:
                    for col in columns:
                        if col['name'] == 'sel':
                            tbl.add_slot('header-cell-sel', _HEADER_SEL_SLOT)
                            tbl.add_slot('body-cell-sel', _BODY_SEL_SLOT)
                        elif col['name'] == 'hostname':
                            tbl.add_slot('header-cell-hostname', _HEADER_SORT_SLOT)
                            tbl.add_slot('body-cell-hostname', _BODY_NAME_SLOT)
                        elif col['name'] == 'status':
                            tbl.add_slot('header-cell-status', _HEADER_SORT_SLOT)
                            tbl.add_slot('body-cell-status', _BODY_STATUS_SLOT)
                        else:
                            tbl.add_slot(f"header-cell-{col['name']}",
                                         _HEADER_SORT_SLOT)
                    tbl.on('nb-sort', _on_sort)
                    tbl.on('nb-sel', _on_sel)
                    tbl.on('nb-sel-all', _on_sel_all)

            table()

            # -- pagination footer ----------------------------------------------
            @ui.refreshable
            def pager() -> None:
                rows = _filtered()
                n = len(rows)
                pages = max(1, -(-n // state['per_page']))
                state['page'] = min(max(1, state['page']), pages)
                a = (state['page'] - 1) * state['per_page'] + 1 if n else 0
                b = min(state['page'] * state['per_page'], n)
                with ui.row().classes('w-full items-center gap-2 mt-2'):
                    ui.label(t('nb.showing').format(a=a, b=b, n=n)) \
                        .classes('text-sm text-muted')
                    ui.space()
                    ui.button(icon='chevron_left',
                              on_click=lambda: (state.update(
                                  page=max(1, state['page'] - 1)), _refresh_all())) \
                        .props('flat dense round :disable="%s"' % (state['page'] <= 1))
                    ui.label(f"{state['page']} / {pages}").classes('text-sm')
                    ui.button(icon='chevron_right',
                              on_click=lambda: (state.update(
                                  page=min(pages, state['page'] + 1)), _refresh_all())) \
                        .props('flat dense round :disable="%s"' % (state['page'] >= pages))
                    ui.select({p: str(p) for p in _PER_PAGE_OPTIONS},
                              value=state['per_page'],
                              label=t('nb.per_page')) \
                        .props('dense outlined').classes('min-w-[110px]') \
                        .on_value_change(lambda e: (
                            state.update(per_page=int(e.value), page=1),
                            _refresh_all()))

            pager()

        # -- filters panel (right, NetBox-style) --------------------------------
        with ui.card().classes('w-[300px] flex-shrink-0 p-4'):
            ui.label(t('nb.filters')).classes('text-lg text-weight-bold mb-2')
            search = ui.input(t('nb.search'), value=state['q']) \
                .props('dense outlined clearable').classes('w-full mb-2')
            search.on('change', lambda: (state.update(q=search.value or '', page=1),
                                         _refresh_all()))
            site_sel = ui.select(
                {None: t('dcim.all'), **{s['id']: s['name'] for s in sites}},
                value=state['f_site'], label=t('dcim.col.site')) \
                .props('dense outlined').classes('w-full mb-2')
            room_sel = ui.select(
                {None: t('dcim.all'), **{r['id']: r['name'] for r in rooms}},
                value=state['f_room'], label=t('dcim.col.room')) \
                .props('dense outlined').classes('w-full mb-2')
            rack_sel = ui.select(
                {None: t('dcim.all'), **{r['id']: r['name'] for r in racks}},
                value=state['f_rack'], label=t('dcim.col.rack')) \
                .props('dense outlined').classes('w-full mb-2')
            status_sel = ui.select(
                {None: t('dcim.all'),
                 **{s: s for s in ('active', 'stock', 'maintenance',
                                   'decommissioned')}},
                value=state['f_status'], label=t('dcim.col.status')) \
                .props('dense outlined').classes('w-full mb-2')
            cat_sel = ui.select(
                {None: t('dcim.all'), **{k: t(v[0]) for k, v in _CATEGORIES.items()}},
                value=state['f_cat'], label=t('dcim.col.category')) \
                .props('dense outlined').classes('w-full mb-2')
            owner_sel = ui.select(
                {None: t('dcim.all'),
                 'operator': t('dcim.owner.operator'),
                 'tenant': t('dcim.owner.tenant')},
                value=state['f_owner'], label=t('dcim.col.owner')) \
                .props('dense outlined').classes('w-full mb-3')

            def _apply(e=None) -> None:
                state.update(f_site=site_sel.value, f_room=room_sel.value,
                             f_rack=rack_sel.value, f_status=status_sel.value,
                             f_cat=cat_sel.value, f_owner=owner_sel.value, page=1)
                _refresh_all()

            for sel in (site_sel, room_sel, rack_sel, status_sel, cat_sel, owner_sel):
                sel.on_value_change(_apply)
            with ui.row().classes('w-full gap-2'):
                ui.button(t('nb.apply'), on_click=_apply).props('no-caps') \
                    .classes('button button-primary flex-grow')

                def _clear() -> None:
                    state.update(q='', f_site=None, f_room=None, f_rack=None,
                                 f_status=None, f_cat=None, f_owner=None, page=1)
                    search.set_value('')
                    site_sel.set_value(None)
                    room_sel.set_value(None)
                    rack_sel.set_value(None)
                    status_sel.set_value(None)
                    cat_sel.set_value(None)
                    owner_sel.set_value(None)
                    _refresh_all()

                ui.button(t('nb.clear'), on_click=_clear).props('outline no-caps')

    # Fallback poll (SSE bumps the dcim counters on the main DCIM pages; this
    # standalone comparison page just polls).
    debug_timer(POLL_SECONDS,
                safe_auto_refresh(lambda: _refresh_all()),
                'nb-devices-poll')
