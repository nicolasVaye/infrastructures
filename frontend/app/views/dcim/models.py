"""DCIM model catalog sub-page (clone + photos)."""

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
    _is_admin, _owner_cell,  _write,
)
from views.dcim.undo import push, push_edit, push_remove

# ================================================================= models
def models_tab(_dialog_scope, admin, cache, refreshers) -> None:
    def _clone_dialog(kind: str, m: dict) -> None:
        dlg = EditDialog(t('dcim.model.clone'),
                         t('dcim.model.clone_desc').format(
                             name=m['model_name']))
        with dlg.field(t('dcim.col.model')):
            name = ui_kit.input(value=f"{m['model_name']} (2)") \
                .props('outlined dense').classes('w-full')
        dlg.require(name)

        def _clone():
            if _call('post', f"/dcim/{kind}/{m['id']}/clone",
                     json={'model_name': name.value}):
                dlg.close()
                notify(t('dcim.model.cloned'), type='positive')

        dlg.track(name)
        dlg.footer(_clone, save_label=t('dcim.model.clone'))
        dlg.open()

    def _delete_model(kind: str):
        # Factory: each model table registers its own async handler
        # (NiceGUI awaits async handlers; the row is e.args).
        async def _handler(e) -> None:
            m = e.args
            # display rows carry localized labels (category/lock) — the
            # undo replays a CREATE, so it needs the RAW record from cache
            cache_key = 'rack_models' if kind == 'rack-models' else 'device_models'
            raw = next((x for x in cache.get(cache_key) or []
                        if x.get('id') == m.get('id')), m)
            with _dialog_scope():
                ok = await confirm_dialog(
                    t('dcim.model.delete_confirm').format(
                        name=m['model_name']),
                    title=t('dcim.delete'), danger=True)
            if not ok:
                return
            if _call('delete', f"/dcim/{kind}/{m['id']}"):
                # models stay HARD-deleted (catalog) — undo re-creates the
                # row from the captured payload (new id)
                payload = {k: v for k, v in raw.items()
                           if k not in ('id', 'created_at', 'actions', 'lock')}
                push({'op': 'post', 'path': f'/dcim/{kind}',
                      'json': payload, 'msg': 'dcim.undo.action'})
                notify(t('dcim.model.deleted'), type='positive')
        return _handler

    def _rack_model_dialog(m: dict | None) -> None:
        dlg = EditDialog(t('dcim.model.edit_rack') if m else t('dcim.model.add_rack'))
        brand = dlg.text(t('dcim.col.brand'), m['brand'] if m else '',
                         required=True)
        model = dlg.text(t('dcim.col.model'),
                         m['model_name'] if m else '', required=True)
        u_size = dlg.number(t('dcim.col.usize'),
                            m['u_size'] if m else 42, min=1, max=60,
                            required=True)
        width = dlg.number(t('dcim.col.width'),
                           m.get('width_mm') if m else None)
        depth = dlg.number(t('dcim.col.depth'),
                            m.get('depth_mm') if m else None)
        feeds = dlg.number(t('dcim.col.feeds'),
                           m.get('power_feeds') if m else None)
        with dlg.field(t('dcim.col.lock')):
            lock = ui_kit.switch(value=bool(m.get('door_lock')) if m else False) \
                .props('dense')

        def _save():
            payload = {'brand': brand.value, 'model_name': model.value,
                       'u_size': int(u_size.value),
                       'width_mm': int(width.value) if width.value else None,
                       'depth_mm': int(depth.value) if depth.value else None,
                       'power_feeds': int(feeds.value) if feeds.value else None,
                       'door_lock': lock.value}
            if m:
                prev = {'brand': m['brand'], 'model_name': m['model_name'],
                        'u_size': m['u_size'], 'width_mm': m.get('width_mm'),
                        'depth_mm': m.get('depth_mm'),
                        'power_feeds': m.get('power_feeds'),
                        'door_lock': bool(m.get('door_lock'))}
                ok = _call('put', f"/dcim/rack-models/{m['id']}", json=payload)
                if ok:
                    push_edit('put', f"/dcim/rack-models/{m['id']}", prev)
            else:
                created = _write('post', '/dcim/rack-models', json=payload)
                ok = created is not None
                if ok:
                    push_remove(f"/dcim/rack-models/{created['id']}")
            if ok:
                dlg.close()
                notify(t('dcim.saved'), type='positive')

        dlg.track(brand, model, u_size, width, depth, feeds, lock)
        dlg.footer(_save,
                   save_label=None if m else t('common.create'))
        dlg.open()

    def _device_model_dialog(m: dict | None) -> None:
        dlg = EditDialog(t('dcim.model.edit_device') if m
                         else t('dcim.model.add_device'))
        # m may be a DISPLAY row (table edit) whose 'category' was replaced
        # by its localized label — only a raw category is a valid select
        # value, anything else would raise ValueError in ui.select.
        cat = m.get('category') if m else None
        category = dlg.select(
            t('dcim.col.category'),
            {c: t(v[0]) for c, v in _CATEGORIES.items()},
            cat if cat in _CATEGORIES else ('server' if not m else 'other'))
        brand = dlg.text(t('dcim.col.brand'), m['brand'] if m else '',
                         required=True)
        model = dlg.text(t('dcim.col.model'),
                         m['model_name'] if m else '', required=True)
        height = dlg.number(t('dcim.col.height_u'),
                            m['height_u'] if m else 1, min=1, max=60,
                            required=True)
        psu = dlg.number(t('dcim.col.psu'),
                         m.get('power_supplies') if m else None)
        watts = dlg.number(t('dcim.col.watts'),
                           m.get('psu_watts') if m else None)

        def _save():
            payload = {'category': category.value, 'brand': brand.value,
                       'model_name': model.value,
                       'height_u': int(height.value),
                       'power_supplies': int(psu.value) if psu.value else None,
                       'psu_watts': int(watts.value) if watts.value else None}
            if m:
                prev = {'category': m['category'], 'brand': m['brand'],
                        'model_name': m['model_name'], 'height_u': m['height_u'],
                        'power_supplies': m.get('power_supplies'),
                        'psu_watts': m.get('psu_watts')}
                ok = _call('put', f"/dcim/device-models/{m['id']}", json=payload)
                if ok:
                    push_edit('put', f"/dcim/device-models/{m['id']}", prev)
            else:
                created = _write('post', '/dcim/device-models', json=payload)
                ok = created is not None
                if ok:
                    push_remove(f"/dcim/device-models/{created['id']}")
            if ok:
                dlg.close()
                notify(t('dcim.saved'), type='positive')

        dlg.track(category, brand, model, height, psu, watts)
        dlg.footer(_save,
                   save_label=None if m else t('common.create'))
        dlg.open()

    def _photos_dialog(entity_type: str, m: dict) -> None:
        """Front/rear photos of a model — displayed in the rack elevation
        map (device blocks and rack side panel). One photo per face;
        uploading a new one replaces the previous. Without any upload the
        built-in library provides a picture auto-matched on brand/model;
        the picker below pins a specific library image (or a category one
        like 'Generic switch') when the auto-match misses."""
        lib_kind = 'rack' if entity_type == 'rack_model' else 'device'
        with _dialog_scope(), ui_kit.dialog() as dialog, ui.column().classes('login-card gap-3') \
                .style('min-width:640px;max-width:820px'):
            ui.label(t('dcim.photos.title').format(name=m['model_name'])) \
                .classes('section-title')
            ui.label(t('dcim.photos.desc')).classes('text-xs text-muted')

            @ui.refreshable
            def photos() -> None:
                atts = _fetch('/dcim/attachments', params={
                    'entity_type': entity_type, 'entity_id': m['id']})
                with ui.row().classes('gap-8 justify-center w-full flex-wrap'):
                    for face in ('front', 'rear'):
                        with ui.column().classes('gap-2 items-center'):
                            ui.label(t(f'dcim.face.{face}')).classes('text-sm text-muted')
                            aid = next((a['id'] for a in atts
                                        if a['kind'] == f'image_{face}'), None)
                            if aid:
                                ui.image(f'/dcim-attachment/{aid}?inline=1') \
                                    .style('max-width:220px;max-height:150px;'
                                           'object-fit:contain;'
                                           'border:1px solid var(--border)')
                                ui.label(t('dcim.photos.source_upload')) \
                                    .classes('text-xs text-faint')

                                async def _rm(aid=aid):
                                    if await confirm_dialog(
                                            t('dcim.photos.delete_confirm'),
                                            title=t('dcim.delete'), danger=True):
                                        if _call('delete', f'/dcim/attachments/{aid}'):
                                            photos.refresh()
                                if admin:
                                    ui_kit.button(icon='delete', color='negative',
                                              on_click=_rm) \
                                        .props('flat dense round')
                            else:
                                url = _lib_url(_lib_match(
                                    lib_kind, m.get('brand', ''),
                                    m.get('model_name', '')), face)
                                if url:
                                    ui.image(url) \
                                        .style('max-width:220px;max-height:150px;'
                                               'object-fit:contain;'
                                               'border:1px dashed var(--border)')
                                    ui.label(t('dcim.photos.source_library')) \
                                        .classes('text-xs text-faint')
                                else:
                                    ui.label(t('dcim.photos.empty')) \
                                        .classes('text-xs text-faint')

            photos()

            if admin:
                with ui.row().classes('gap-8 justify-center w-full flex-wrap'):
                    for face in ('front', 'rear'):
                        with ui.column().classes('gap-1 items-center'):
                            ui.label(t(f'dcim.face.{face}')) \
                                .classes('text-xs text-muted')

                            async def _upload(e, face=face):
                                raw = e.content.read if callable(e.content) \
                                    else e.content
                                if not isinstance(raw, (bytes, bytearray)):
                                    raw = bytes(raw or b'')
                                atts = _fetch('/dcim/attachments', params={
                                    'entity_type': entity_type,
                                    'entity_id': m['id']})
                                old = next((a['id'] for a in atts
                                            if a['kind'] == f'image_{face}'), None)
                                if old and not _call('delete',
                                                     f'/dcim/attachments/{old}'):
                                    return
                                if _call('post', '/dcim/attachments', json={
                                        'entity_type': entity_type,
                                        'entity_id': m['id'],
                                        'kind': f'image_{face}',
                                        'filename': e.name,
                                        'mime': e.type or 'image/jpeg',
                                        'data': base64.b64encode(raw).decode()}):
                                    notify(t('dcim.photos.uploaded'), type='positive')
                                    photos.refresh()

                            ui.upload(on_upload=_upload, auto_upload=True) \
                                .props('flat bordered dense accept="image/*"') \
                                .classes('w-[220px]') \
                                .tooltip(t('dcim.photos.upload'))

            # Built-in image library picker: pin any shipped image.
            lib = [e for e in _library() if e['kind'] == lib_kind]
            if lib:
                ui.element('div').classes('divider my-2')
                ui.label(t('dcim.photos.library')).classes('text-sm text-muted')
                ui.label(t('dcim.photos.library_hint')) \
                    .classes('text-xs text-faint')

                def _use_lib(entry: dict, face: str) -> None:
                    def _run():
                        path = _LIB_DIR / entry['files'][face]
                        try:
                            data = base64.b64encode(
                                path.read_bytes()).decode()
                        except OSError:
                            notify(t('dcim.error'), type='negative')
                            return
                        atts = _fetch('/dcim/attachments', params={
                            'entity_type': entity_type, 'entity_id': m['id']})
                        old = next((a['id'] for a in atts
                                    if a['kind'] == f'image_{face}'), None)
                        if old and not _call('delete',
                                             f'/dcim/attachments/{old}'):
                            return
                        if _call('post', '/dcim/attachments', json={
                                'entity_type': entity_type,
                                'entity_id': m['id'],
                                'kind': f'image_{face}',
                                'filename': entry['files'][face],
                                'mime': 'image/svg+xml',
                                'data': data}):
                            notify(t('dcim.photos.library_used'), type='positive')
                            photos.refresh()
                    _run()

                with ui.grid(columns=3).classes('gap-2 w-full'):
                    for entry in lib:
                        with ui.column().classes('gap-1 p-2 rounded') \
                                .style('border:1px solid var(--border)'):
                            ui.image(f"/assets/dcim/{entry['files']['front']}") \
                                .style('height:64px;object-fit:contain')
                            ui.label((f"{entry['brand'].title()} "
                                      f"{entry['model']}")
                                     if entry['brand'] else entry['model']) \
                                .classes('text-xs') \
                                .style('white-space:nowrap;overflow:hidden;'
                                       'text-overflow:ellipsis')
                            if admin:
                                with ui.row().classes('gap-1'):
                                    ui_kit.button(icon='flip_to_front',
                                              on_click=lambda _e=entry:
                                              _use_lib(_e, 'front')) \
                                        .props('flat dense round') \
                                        .tooltip(t('dcim.photos.use_front'))
                                    ui_kit.button(icon='flip_to_back',
                                              on_click=lambda _e=entry:
                                              _use_lib(_e, 'rear')) \
                                        .props('flat dense round') \
                                        .tooltip(t('dcim.photos.use_rear'))

            with ui.row().classes('justify-end'):
                ui_kit.button(t('common.close'), on_click=dialog.close) \
                    .props('no-caps').classes('button button-secondary')
            dialog.open()

    @ui.refreshable
    def models_tables() -> None:
        admin_actions = ([_act('content_copy', 'clone', 'info'),
                          _act('edit', 'edit'),
                          _act('delete', 'remove', 'negative')] if admin else [])
        photo_actions = [_act('image', 'photos', 'info')]

        # e.args of the table actions is the DISPLAY row: 'category' (device
        # table) and 'lock' (rack table) hold localized labels there. The
        # edit dialogs need the RAW record — resolve it from the cache by id.
        def _raw_row(rows, e):
            rid = e.args.get('id') if isinstance(e.args, dict) else None
            return next((m for m in rows or [] if m.get('id') == rid), e.args)

        # Client-side pagination: the devicetype-library import can bring
        # ~900 models — rendering all rows + 3 buttons each took seconds.
        _pagination = {'rowsPerPage': 50, 'rowsPerPageOptions': [25, 50, 100, 0],
                       'sortBy': 'brand', 'descending': False}

        ui.label(t('dcim.models.rack')).classes('font-semi text-base mt-1')
        if admin:
            with ui.row().classes('justify-end mb-1'):
                ui_kit.button(t('dcim.model.add_rack'), icon='add',
                          on_click=lambda: _rack_model_dialog(None)) \
                    .props('no-caps dense').classes('button button-primary')
        rack_rows = [dict(m, lock=t('common.yes') if m.get('door_lock') else t('common.no'),
                          actions=photo_actions + admin_actions)
                     for m in cache['rack_models'] or []]
        with ui_kit.table(
            columns=[
                {'name': 'brand', 'label': t('dcim.col.brand'), 'field': 'brand', 'align': 'left'},
                {'name': 'model', 'label': t('dcim.col.model'), 'field': 'model_name', 'align': 'left'},
                {'name': 'u', 'label': t('dcim.col.usize'), 'field': 'u_size', 'align': 'left'},
                {'name': 'width', 'label': t('dcim.col.width'), 'field': 'width_mm', 'align': 'left'},
                {'name': 'depth', 'label': t('dcim.col.depth'), 'field': 'depth_mm', 'align': 'left'},
                {'name': 'feeds', 'label': t('dcim.col.feeds'), 'field': 'power_feeds', 'align': 'left'},
                {'name': 'lock', 'label': t('dcim.col.lock'), 'field': 'lock', 'align': 'left'},
                {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
            ],
            rows=rack_rows, row_key='id', pagination=_pagination,
        ).classes('w-full mb-4 dcim-table') as table:
            table.add_slot('body-cell-actions', _ACTIONS_SLOT)
            table.on('photos', lambda e: _photos_dialog('rack_model', e.args))
            table.on('clone', lambda e: _clone_dialog('rack-models', e.args))
            table.on('edit', lambda e: _rack_model_dialog(
                _raw_row(cache['rack_models'], e)))
            table.on('remove', _delete_model('rack-models'))

        ui.label(t('dcim.models.device')).classes('font-semi text-base mt-2')
        if admin:
            with ui.row().classes('justify-end mb-1'):
                ui_kit.button(t('dcim.model.add_device'), icon='add',
                          on_click=lambda: _device_model_dialog(None)) \
                    .props('no-caps dense').classes('button button-primary')
        device_rows = [dict(m, category=t(_CATEGORIES.get(m['category'], ('dcim.cat.other',))[0]),
                             actions=photo_actions + admin_actions)
                       for m in cache['device_models'] or []]
        with ui_kit.table(
            columns=[
                {'name': 'category', 'label': t('dcim.col.category'), 'field': 'category', 'align': 'left'},
                {'name': 'brand', 'label': t('dcim.col.brand'), 'field': 'brand', 'align': 'left'},
                {'name': 'model', 'label': t('dcim.col.model'), 'field': 'model_name', 'align': 'left'},
                {'name': 'u', 'label': t('dcim.col.height_u'), 'field': 'height_u', 'align': 'left'},
                {'name': 'psu', 'label': t('dcim.col.psu'), 'field': 'power_supplies', 'align': 'left'},
                {'name': 'watts', 'label': t('dcim.col.watts'), 'field': 'psu_watts', 'align': 'left'},
                {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
            ],
            rows=device_rows, row_key='id', pagination=_pagination,
        ).classes('w-full dcim-table') as table:
            table.add_slot('body-cell-actions', _ACTIONS_SLOT)
            table.on('photos', lambda e: _photos_dialog('device_model', e.args))
            table.on('clone', lambda e: _clone_dialog('device-models', e.args))
            table.on('edit', lambda e: _device_model_dialog(
                _raw_row(cache['device_models'], e)))
            table.on('remove', _delete_model('device-models'))

    refreshers['models'] = models_tables.refresh
    models_tables()

