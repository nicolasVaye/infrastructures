"""Admin page /job-sources: git sources per job_type + the job_types registry
(chantiers 4/D8/D9 and D1/D3, D12).

Refreshed by the SSE `job_sources_changed` signal.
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


def _fetch_sources() -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/job-sources')
    except Exception:
        return []


def _fetch_types() -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/job-types')
    except Exception:
        return []


def _fetch_secrets() -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/job-secrets')
    except Exception:
        return []


def content() -> None:
    page_header(t('jsources.title'), t('jsources.subtitle'))

    def _source_dialog(source: dict | None) -> None:
        creating = source is None
        secrets = _fetch_secrets()
        dlg = EditDialog(t('jsources.create') if creating else t('jsources.edit'),
                         t('jsources.deploy_hint'))
        job_type = dlg.text(t('jsources.job_type'),
                            value=source['job_type'] if source else '',
                            hint=t('jsources.job_type_hint'))
        repo = dlg.text(t('jsources.repo_url'), value=(source or {}).get('repo_url') or '')
        branch = dlg.text(t('jsources.branch'), value=(source or {}).get('branch') or 'main')
        entry = dlg.text(t('jsources.entrypoint'), value=(source or {}).get('entrypoint') or 'run.sh')
        lock = dlg.text(t('jsources.lockfile'), value=(source or {}).get('lockfile') or 'requirements.txt',
                        hint=t('jsources.lockfile_hint'))
        ref = dlg.text(t('jsources.default_ref'), value=(source or {}).get('default_ref') or '')
        deploy = dlg.select(t('jsources.deploy_key'),
                            {s['id']: s['name'] for s in secrets},
                            value=(source or {}).get('deploy_key_secret_id')
                            or (secrets[0]['id'] if secrets else None))
        if creating:
            dlg.require(job_type, repo, deploy)
        dlg.track(job_type, repo, branch, entry, lock, ref, deploy)

        def _save() -> None:
            payload = {
                'repo_url': repo.value.strip(),
                'branch': branch.value.strip() or 'main',
                'entrypoint': entry.value.strip() or 'run.sh',
                'lockfile': lock.value.strip() or 'requirements.txt',
                'default_ref': ref.value.strip() or None,
                'deploy_key_secret_id': int(deploy.value),
            }
            if creating:
                payload['job_type'] = job_type.value.strip()
            try:
                with get_session() as api:
                    if creating:
                        api.post('/job-sources', json=payload)
                    else:
                        api.patch(f"/job-sources/{source['id']}", json=payload)
            except Exception as exc:
                if handle_write_error(exc):
                    return
                notify(str(getattr(exc, 'detail', exc)), type='negative')
                return
            dlg.close()
            notify(t('jsources.created_msg') if creating else t('jsources.updated_msg'),
                   type='positive')
            panel.refresh()

        dlg.footer(_save, save_label=t('common.create') if creating else t('common.save'))
        dlg.open()

    async def _delete_source(row: dict) -> None:
        confirmed = await confirm_dialog(
            t('jsources.delete_confirm').format(job_type=row['job_type']),
            title=t('jsources.delete'), danger=True)
        if not confirmed:
            return
        try:
            with get_session() as api:
                api.delete(f"/job-sources/{row['id']}")
        except Exception as exc:
            if handle_write_error(exc):
                return
            notify(str(getattr(exc, 'detail', exc)), type='negative')
            return
        notify(t('jsources.deleted_msg').format(job_type=row['job_type']), type='warning')
        panel.refresh()

    def _type_dialog(jt: dict) -> None:
        dlg = EditDialog(t('jsources.type_edit').format(job_type=jt['job_type']),
                         t('jsources.type_hint'))
        desc = dlg.text(t('jsources.col.desc'), value=jt.get('description') or '')
        maxdur = dlg.number(t('jsources.col.max_duration'), value=jt['max_duration_seconds'],
                            hint=t('jsources.max_duration_hint'))
        redel = dlg.number(t('jsources.col.redelivery'), value=jt['redelivery_window_seconds'],
                           hint=t('jsources.redelivery_hint'))
        with dlg.field(t('jsources.col.idempotent'), hint=t('jsources.idempotent_hint')):
            idem = ui_kit.switch(value=bool(jt.get('idempotent'))).classes('w-full')
        dlg.track(desc, maxdur, redel, idem)

        def _save() -> None:
            try:
                with get_session() as api:
                    api.patch(f"/job-types/{jt['job_type']}", json={
                        'description': desc.value or None,
                        'max_duration_seconds': int(maxdur.value or 900),
                        'redelivery_window_seconds': int(redel.value or 0),
                        'idempotent': bool(idem.value),
                    })
            except Exception as exc:
                if handle_write_error(exc):
                    return
                notify(str(getattr(exc, 'detail', exc)), type='negative')
                return
            dlg.close()
            notify(t('jsources.type_updated'), type='positive')
            panel.refresh()

        dlg.footer(_save)
        dlg.open()

    @ui.refreshable
    def panel() -> None:
        sources = _fetch_sources()
        types = _fetch_types()

        with ui.row().classes('w-full justify-end'):
            ui_kit.button(t('jsources.create'), icon='add',
                      on_click=lambda: _source_dialog(None)).classes('button button-primary')

        cols = [
            {'name': 'job_type', 'label': t('jsources.col.job_type'), 'field': 'job_type', 'align': 'left'},
            {'name': 'repo_url', 'label': t('jsources.repo_url'), 'field': 'repo_url', 'align': 'left'},
            {'name': 'branch', 'label': t('jsources.branch'), 'field': 'branch', 'align': 'left'},
            {'name': 'entrypoint', 'label': t('jsources.entrypoint'), 'field': 'entrypoint', 'align': 'left'},
            {'name': 'lockfile', 'label': t('jsources.lockfile'), 'field': 'lockfile', 'align': 'left'},
            {'name': 'deploy_key_secret_id', 'label': t('jsources.deploy_key'), 'field': 'deploy_key_secret_id', 'align': 'left'},
            {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
        ]
        rows = [{**s, 'actions': [
            {'event': 'edit', 'icon': 'edit', 'tip': t('jsources.tip.edit')},
            {'event': 'delete', 'icon': 'delete', 'color': 'negative',
             'tip': t('jsources.tip.delete')},
        ]} for s in sources]
        with ui.element('div').classes('card w-full p-0 mb-6'):
            tbl = ui_kit.table(columns=cols, rows=rows, row_key='id', pagination=0).classes('w-full')
            tbl.add_slot('body-cell-actions', _ACTIONS_SLOT)
            tbl.on('edit', lambda e: _source_dialog(e.args))
            tbl.on('delete', lambda e: _delete_source(e.args))
        if not rows:
            with ui.column().classes('card w-full items-center gap-2 p-6'):
                ui.label(t('jsources.empty')).classes('text-muted')

        # -- job types registry ----------------------------------------------
        with ui.row().classes('w-full items-center gap-2 mb-2'):
            ui_kit.icon('category', size='1rem').classes('text-muted')
            ui.label(t('jsources.types_title')).classes('card-title')
        tcols = [
            {'name': 'job_type', 'label': t('jsources.col.job_type'), 'field': 'job_type', 'align': 'left'},
            {'name': 'description', 'label': t('jsources.col.desc'), 'field': 'description', 'align': 'left'},
            {'name': 'max_duration_seconds', 'label': t('jsources.col.max_duration'), 'field': 'max_duration_seconds', 'align': 'left'},
            {'name': 'redelivery_window_seconds', 'label': t('jsources.col.redelivery'), 'field': 'redelivery_window_seconds', 'align': 'left'},
            {'name': 'idempotent', 'label': t('jsources.col.idempotent'), 'field': 'idempotent', 'align': 'left'},
            {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
        ]
        trows = [{
            **jt,
            'description': jt.get('description') or '—',
            'idempotent': t('common.yes') if jt.get('idempotent') else t('common.no'),
            'actions': [{'event': 'edit', 'icon': 'edit', 'tip': t('jsources.tip.edit_type')}],
        } for jt in types]
        with ui.element('div').classes('card w-full p-0'):
            ttbl = ui_kit.table(columns=tcols, rows=trows, row_key='job_type', pagination=0).classes('w-full')
            ttbl.add_slot('body-cell-actions', _ACTIONS_SLOT)
            ttbl.on('edit', lambda e: _type_dialog(e.args))

    panel()

    seen = {'n': app.storage.user.get('job_sources_refresh_counter', 0)}

    def _on_event() -> None:
        n = app.storage.user.get('job_sources_refresh_counter', 0)
        if n != seen['n']:
            seen['n'] = n
            panel.refresh()

    debug_timer(1.0, _on_event, 'job-sources-sse')
