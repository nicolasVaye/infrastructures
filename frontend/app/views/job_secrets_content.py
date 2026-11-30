"""Admin page /job-secrets: the job secret vault + link matrix (chantier 2, D12).

P6 reminder shown in the UI: the plaintext is accepted once at write time
and NEVER displayed again — the table and dialogs only carry metadata.
Refreshed by the SSE `job_secrets_changed` signal.
"""

from __future__ import annotations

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


def _fetch_secrets() -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/job-secrets')
    except Exception:
        return []


def _fetch_links() -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/job-secret-links')
    except Exception:
        return []


def content() -> None:
    page_header(t('jsecrets.title'), t('jsecrets.subtitle'))

    def _secret_dialog(secret: dict | None) -> None:
        creating = secret is None
        dlg = EditDialog(t('jsecrets.create') if creating else t('jsecrets.edit'),
                         t('jsecrets.never_shown'))
        name = dlg.text(t('jsecrets.name'), value=secret['name'] if secret else '')
        desc = dlg.text(t('jsecrets.description'), value=(secret or {}).get('description') or '')
        with dlg.field(t('jsecrets.secret'),
                       hint=t('jsecrets.secret_hint') if creating else t('jsecrets.secret_keep')):
            pw = ui_kit.input(password=True, password_toggle_button=True,
                          placeholder=t('jsecrets.secret_keep') if not creating else None) \
                .props('outlined dense').classes('w-full')
        rotation = dlg.text(t('jsecrets.rotation_hint'),
                            value=(secret or {}).get('rotation_hint') or '')
        tenant = dlg.number(t('jsecrets.tenant'), value=(secret or {}).get('tenant_id'),
                            hint=t('jsecrets.tenant_hint'))
        if creating:
            dlg.require(name, pw)
        dlg.track(name, desc, pw, rotation, tenant)

        def _save() -> None:
            payload: dict = {'description': desc.value or None,
                             'rotation_hint': rotation.value or None,
                             'tenant_id': int(tenant.value) if tenant.value else None}
            if creating:
                payload['name'] = name.value.strip()
                payload['secret'] = pw.value
            elif pw.value:
                payload['secret'] = pw.value  # replace, never reveal the old one
            try:
                with get_session() as api:
                    if creating:
                        api.post('/job-secrets', json=payload)
                    else:
                        api.patch(f"/job-secrets/{secret['id']}", json=payload)
            except Exception as exc:
                if handle_write_error(exc):
                    return
                notify(str(getattr(exc, 'detail', exc)), type='negative')
                return
            dlg.close()
            notify(t('jsecrets.created_msg') if creating else t('jsecrets.updated_msg'),
                   type='positive')
            panel.refresh()

        dlg.footer(_save, save_label=t('common.create') if creating else t('common.save'))
        dlg.open()

    async def _delete_secret(row: dict) -> None:
        confirmed = await confirm_dialog(
            t('jsecrets.delete_confirm').format(name=row['name']),
            title=t('jsecrets.delete'), danger=True)
        if not confirmed:
            return
        try:
            with get_session() as api:
                api.delete(f"/job-secrets/{row['id']}")
        except Exception as exc:
            if handle_write_error(exc):
                return
            # 409 = still linked: show the backend's explicit message
            notify(str(getattr(exc, 'detail', exc)), type='negative')
            return
        notify(t('jsecrets.deleted_msg').format(name=row['name']), type='warning')
        panel.refresh()

    def _link_dialog() -> None:
        secrets = _fetch_secrets()
        if not secrets:
            notify(t('jsecrets.link_need_secret'), type='warning')
            return
        dlg = EditDialog(t('jsecrets.link_add'), t('jsecrets.link_hint'))
        job_type = dlg.text(t('jsecrets.link_job_type'), hint=t('jsecrets.link_job_type_hint'))
        secret_sel = dlg.select(t('jsecrets.link_secret'),
                                {s['id']: s['name'] for s in secrets}, value=secrets[0]['id'])
        dlg.require(job_type, secret_sel)

        def _save() -> None:
            try:
                with get_session() as api:
                    api.post('/job-secret-links',
                             json={'job_type': job_type.value.strip(),
                                   'secret_id': int(secret_sel.value)})
            except Exception as exc:
                if handle_write_error(exc):
                    return
                notify(str(getattr(exc, 'detail', exc)), type='negative')
                return
            dlg.close()
            notify(t('jsecrets.link_created'), type='positive')
            panel.refresh()

        dlg.footer(_save, save_label=t('common.create'))
        dlg.open()

    async def _unlink(row: dict) -> None:
        confirmed = await confirm_dialog(
            t('jsecrets.link_delete_confirm').format(job_type=row['job_type'],
                                                     secret=row['secret_name']),
            title=t('jsecrets.link_delete'), danger=True)
        if not confirmed:
            return
        try:
            with get_session() as api:
                api.delete(f"/job-secret-links/{row['id']}")
        except Exception as exc:
            if handle_write_error(exc):
                return
            notify(str(getattr(exc, 'detail', exc)), type='negative')
            return
        notify(t('jsecrets.link_deleted'), type='warning')
        panel.refresh()

    @ui.refreshable
    def panel() -> None:
        secrets = _fetch_secrets()
        links = _fetch_links()

        with ui.row().classes('w-full justify-end gap-2'):
            ui_kit.button(t('jsecrets.link_add'), icon='link', on_click=_link_dialog) \
                .classes('button button-secondary')
            ui_kit.button(t('jsecrets.create'), icon='add', on_click=lambda: _secret_dialog(None)) \
                .classes('button button-primary')

        # -- secrets table ---------------------------------------------------
        cols = [
            {'name': 'name', 'label': t('jsecrets.col.name'), 'field': 'name', 'align': 'left'},
            {'name': 'description', 'label': t('jsecrets.col.desc'), 'field': 'description', 'align': 'left'},
            {'name': 'rotation_hint', 'label': t('jsecrets.col.rotation'), 'field': 'rotation_hint', 'align': 'left'},
            {'name': 'tenant_id', 'label': t('jsecrets.col.tenant'), 'field': 'tenant_id', 'align': 'left'},
            {'name': 'updated_at', 'label': t('jsecrets.col.updated'), 'field': 'updated_at', 'align': 'left'},
            {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
        ]
        rows = [{
            **s,
            'description': s.get('description') or '—',
            'rotation_hint': s.get('rotation_hint') or '—',
            'tenant_id': s.get('tenant_id') if s.get('tenant_id') is not None else '—',
            'updated_at': format_local(s.get('updated_at')),
            'actions': [
                {'event': 'edit', 'icon': 'edit', 'tip': t('jsecrets.tip.edit')},
                {'event': 'delete', 'icon': 'delete', 'color': 'negative',
                 'tip': t('jsecrets.tip.delete')},
            ],
        } for s in secrets]
        with ui.element('div').classes('card w-full p-0 mb-6'):
            tbl = ui_kit.table(columns=cols, rows=rows, row_key='id', pagination=0).classes('w-full')
            tbl.add_slot('body-cell-actions', _ACTIONS_SLOT)
            tbl.on('edit', lambda e: _secret_dialog(e.args))
            tbl.on('delete', lambda e: _delete_secret(e.args))
        if not rows:
            with ui.column().classes('card w-full items-center gap-2 p-6'):
                ui.label(t('jsecrets.empty')).classes('text-muted')

        # -- link matrix ------------------------------------------------------
        with ui.row().classes('w-full items-center gap-2 mb-2'):
            ui_kit.icon('link', size='1rem').classes('text-muted')
            ui.label(t('jsecrets.links_title')).classes('card-title')
            ui.label(t('jsecrets.links_desc')).classes('text-xs text-muted')
        lcols = [
            {'name': 'job_type', 'label': t('jsecrets.col.job_type'), 'field': 'job_type', 'align': 'left'},
            {'name': 'secret_name', 'label': t('jsecrets.col.secret'), 'field': 'secret_name', 'align': 'left'},
            {'name': 'tenant_id', 'label': t('jsecrets.col.tenant'), 'field': 'tenant_id', 'align': 'left'},
            {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
        ]
        lrows = [{
            **l,
            'tenant_id': l.get('tenant_id') if l.get('tenant_id') is not None else '—',
            'actions': [{'event': 'unlink', 'icon': 'link_off', 'color': 'negative',
                         'tip': t('jsecrets.tip.unlink')}],
        } for l in links]
        with ui.element('div').classes('card w-full p-0'):
            ltbl = ui_kit.table(columns=lcols, rows=lrows, row_key='id', pagination=0).classes('w-full')
            ltbl.add_slot('body-cell-actions', _ACTIONS_SLOT)
            ltbl.on('unlink', lambda e: _unlink(e.args))

    panel()

    seen = {'n': app.storage.user.get('job_secrets_refresh_counter', 0)}

    def _on_event() -> None:
        n = app.storage.user.get('job_secrets_refresh_counter', 0)
        if n != seen['n']:
            seen['n'] = n
            panel.refresh()

    debug_timer(1.0, _on_event, 'job-secrets-sse')
