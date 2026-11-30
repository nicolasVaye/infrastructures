"""Admin page /workers: the execution-worker fleet (TO_DO.jobs_scheduling, D12).

Minimal functional UI: create a worker (the api_key is shown ONCE in a
dialog), list with live state (online = heartbeat within the stale
threshold), revoke (kick: deactivates + revokes its job tokens), delete,
and a health card (running jobs, expired leases). Refreshed by the SSE
`workers_changed` signal.
"""

from __future__ import annotations

import json

from nicegui import app, ui

import ui_kit

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.elevation import handle_write_error
from components.notifications import notify
from core.database import get_session
from services.i18n import t
from services.tz import format_local
from views._common import debug_timer, page_header

_ACTIONS_SLOT = '''
    <q-td :props="props" auto-width>
        <q-btn v-for="btn in props.row.actions" :key="btn.event"
               flat dense round :icon="btn.icon"
               :color="btn.color || 'primary'"
               @click.stop="$parent.$emit(btn.event, props.row)">
            <q-tooltip>{{ btn.tip }}</q-tooltip>
        </q-btn>
    </q-td>
'''

def _columns() -> list[dict]:
    # Built lazily: t() touches the i18n observable, which must NOT be created
    # at module import time (it would flip NiceGUI into script mode and
    # ui.run would refuse to start because of the @ui.page routes).
    return [
        {'name': 'name', 'label': t('workers.col.name'), 'field': 'name', 'align': 'left'},
        {'name': 'state', 'label': t('workers.col.state'), 'field': 'state', 'align': 'left'},
        {'name': 'last_seen', 'label': t('workers.col.last_seen'), 'field': 'last_seen', 'align': 'left'},
        {'name': 'cidrs', 'label': t('workers.col.cidrs'), 'field': 'cidrs', 'align': 'left'},
        {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
    ]


def _fetch_workers() -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/workers')
    except Exception:
        return []


def _fetch_health() -> dict | None:
    try:
        with get_session() as api:
            return api.get('/workers/health')
    except Exception:
        return None


def content() -> None:
    page_header(t('workers.title'), t('workers.subtitle'))

    def _create_dialog() -> None:
        dlg = EditDialog(t('workers.create'), t('workers.create_hint'))
        name = dlg.text(t('workers.name'), hint=t('workers.name_hint'))
        label = dlg.text(t('workers.label'))
        with dlg.field(t('workers.cidrs'), hint=t('workers.cidrs_hint')):
            cidrs = ui.textarea(value='127.0.0.0/8').props('outlined dense autogrow') \
                .classes('w-full').style('font-family: monospace;')
        dlg.require(name)

        def _save() -> None:
            cidr_list = [c.strip() for c in (cidrs.value or '').splitlines() if c.strip()]
            try:
                with get_session() as api:
                    out = api.post('/workers', json={
                        'name': name.value.strip(), 'label': label.value or None,
                        'cidr_allowlist': cidr_list})
            except Exception as exc:
                if handle_write_error(exc):
                    return
                notify(str(getattr(exc, 'detail', exc)), type='negative')
                return
            dlg.close()
            notify(t('workers.created_msg'), type='positive')
            _show_api_key_once(out['api_key'])
            panel.refresh()

        dlg.footer(_save, save_label=t('common.create'))
        dlg.open()

    def _show_api_key_once(api_key: str) -> None:
        """The one-time api_key dialog — copy button, never persisted."""
        with ui_kit.dialog() as dlg, ui.column().classes('card gap-3 p-6') \
                .style('min-width: 460px;'):
            ui.label(t('workers.key_title')).classes('card-title')
            ui.label(t('workers.key_hint')).classes('text-sm text-muted')
            with ui.row().classes('w-full items-center gap-2'):
                ui_kit.input(value=api_key).props('readonly outlined dense') \
                    .classes('flex-1').style('font-family: monospace;')
                ui_kit.button(icon='content_copy', on_click=lambda: (
                    ui.run_javascript('navigator.clipboard.writeText('
                                      + json.dumps(api_key) + ')'),
                    notify(t('workers.copied'), type='positive'))) \
                    .props('flat dense round').tooltip(t('workers.copy'))
            with ui.row().classes('w-full justify-end'):
                ui_kit.button(t('common.close'), on_click=dlg.close).classes('button button-primary')
        dlg.open()

    def _edit_dialog(row: dict) -> None:
        dlg = EditDialog(t('workers.edit_title').format(name=row['name']))
        label = dlg.text(t('workers.label'), value=row.get('label') or '')
        with dlg.field(t('workers.cidrs'), hint=t('workers.cidrs_hint')):
            cidrs = ui.textarea(value='\n'.join(row.get('cidr_allowlist') or [])) \
                .props('outlined dense autogrow').classes('w-full') \
                .style('font-family: monospace;')
        active = dlg.select(t('workers.col.state'),
                            {'true': t('workers.state.online'),
                             'false': t('workers.state.offline')},
                            value='true' if row['is_active'] else 'false')
        dlg.track(label, cidrs, active)

        def _save() -> None:
            cidr_list = [c.strip() for c in (cidrs.value or '').splitlines() if c.strip()]
            try:
                with get_session() as api:
                    api.patch(f"/workers/{row['id']}", json={
                        'label': label.value or None, 'cidr_allowlist': cidr_list,
                        'is_active': active.value == 'true'})
            except Exception as exc:
                if handle_write_error(exc):
                    return
                notify(str(getattr(exc, 'detail', exc)), type='negative')
                return
            dlg.close()
            notify(t('workers.updated_msg'), type='positive')
            panel.refresh()

        dlg.footer(_save)
        dlg.open()

    async def _revoke(row: dict) -> None:
        confirmed = await confirm_dialog(
            t('workers.revoke_confirm').format(name=row['name']),
            title=t('workers.revoke'), danger=True)
        if not confirmed:
            return
        try:
            with get_session() as api:
                api.post(f"/workers/{row['id']}/revoke")
        except Exception as exc:
            if handle_write_error(exc):
                return
            notify(str(getattr(exc, 'detail', exc)), type='negative')
            return
        notify(t('workers.revoked_msg').format(name=row['name']), type='warning')
        panel.refresh()

    async def _delete(row: dict) -> None:
        confirmed = await confirm_dialog(
            t('workers.delete_confirm').format(name=row['name']),
            title=t('workers.delete'), danger=True)
        if not confirmed:
            return
        try:
            with get_session() as api:
                api.delete(f"/workers/{row['id']}")
        except Exception as exc:
            if handle_write_error(exc):
                return
            notify(str(getattr(exc, 'detail', exc)), type='negative')
            return
        notify(t('workers.deleted_msg').format(name=row['name']), type='warning')
        panel.refresh()

    @ui.refreshable
    def panel() -> None:
        workers = _fetch_workers()
        health = _fetch_health() or {}
        with ui.row().classes('w-full justify-end'):
            ui_kit.button(t('workers.create'), icon='add', on_click=_create_dialog) \
                .classes('button button-primary')

        # health strip
        with ui.element('div').classes('card w-full p-4 mb-4 flex gap-6 items-center'):
            ui_kit.icon('monitor_heart', size='1.4rem').classes('text-info')
            ui.label(t('workers.health_title')).classes('card-title')
            ui.label(t('workers.running_jobs').format(
                n=health.get('running_jobs', 0))).classes('text-sm')
            expired = health.get('lease_expired_running') or []
            if expired:
                with ui.element('span').classes('badge badge-negative'):
                    ui.label(t('workers.lease_expired').format(n=len(expired)))
            with ui.element('span').classes(
                    'badge ' + ('badge-success' if any(w['connected'] for w in workers)
                                else 'badge-default')):
                online = sum(1 for w in workers if w['connected'])
                ui.label(t('workers.online_count').format(online=online, total=len(workers)))

        rows = []
        for w in workers:
            rows.append({
                'id': w['id'], 'name': w['name'],
                'state': (t('workers.state.online') if w['connected']
                          else t('workers.state.offline')),
                'state_badge': 'badge-success' if w['connected'] else 'badge-default',
                'last_seen': format_local(w['last_seen_at']) if w.get('last_seen_at') else '—',
                'cidrs': ', '.join(w.get('cidr_allowlist') or []),
                'is_active': w['is_active'],
                'label': w.get('label'),
                'cidr_allowlist': w.get('cidr_allowlist') or [],
                'actions': [
                    {'event': 'edit', 'icon': 'edit', 'tip': t('workers.tip.edit')},
                    {'event': 'revoke', 'icon': 'block', 'color': 'negative',
                     'tip': t('workers.tip.revoke')},
                    {'event': 'delete', 'icon': 'delete', 'color': 'negative',
                     'tip': t('workers.tip.delete')},
                ],
            })
        with ui.element('div').classes('card w-full p-0'):
            table = ui_kit.table(columns=_columns(), rows=rows, row_key='id', pagination=0) \
                .classes('w-full')
            table.add_slot('body-cell-state', '''
    <q-td :props="props"><span :class="'badge ' + props.row.state_badge">{{ props.row.state }}</span></q-td>
''')
            table.add_slot('body-cell-actions', _ACTIONS_SLOT)
            table.on('edit', lambda e: _edit_dialog(e.args))
            table.on('revoke', lambda e: _revoke(e.args))
            table.on('delete', lambda e: _delete(e.args))
        if not rows:
            with ui.column().classes('card w-full items-center gap-2 p-8 mt-2'):
                ui_kit.icon('dns', size='2rem').classes('text-muted')
                ui.label(t('workers.empty')).classes('text-muted')

    panel()

    seen = {'n': app.storage.user.get('workers_refresh_counter', 0)}

    def _on_event() -> None:
        n = app.storage.user.get('workers_refresh_counter', 0)
        if n != seen['n']:
            seen['n'] = n
            panel.refresh()

    debug_timer(1.0, _on_event, 'workers-sse')
