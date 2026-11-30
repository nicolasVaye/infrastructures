"""Personal password vault.

A simple, secure personal store: searchable by name (the non-secret
metadata), password auto-generation on create, and the SECRET itself is
encrypted at rest by the backend (Fernet — see app/core/vault.py), so a
database dump reveals nothing. The plaintext only ever appears in the
reveal dialog, one entry at a time — never in the table.
"""

from __future__ import annotations

import json
import secrets

from nicegui import app, ui

import ui_kit

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.notifications import notify
from core.database import get_session
from services.i18n import t
from views._common import debug_timer, page_header

# Auto-generation policy: length + the four classes, shuffled.
_GEN_LEN = 20
_GEN_ALPHABETS = (
    'abcdefghijklmnopqrstuvwxyz',
    'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
    '0123456789',
    '!@#$%^&*()-_=+[]{};:,.<>?',
)


def _generate_password() -> str:
    """One char of every class first (the policy is guaranteed), then
    random fill, then a Fisher-Yates shuffle driven by secrets."""
    chars = [secrets.choice(alpha) for alpha in _GEN_ALPHABETS]
    all_chars = ''.join(_GEN_ALPHABETS)
    chars += [secrets.choice(all_chars) for _ in range(_GEN_LEN - len(chars))
              or []]
    shuffled = list(chars)
    for i in range(len(shuffled) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        shuffled[i], shuffled[j] = shuffled[j], shuffled[i]
    return ''.join(shuffled)


def _fetch_entries(q: str = '') -> list[dict]:
    try:
        with get_session() as api:
            return api.get('/passwords', params={'q': q} if q else {})
    except Exception:
        return []


# Action buttons rendered by the actions slot: events are emitted by the
# Vue template and handled in Python via table.on(...) — the DCIM
# pattern (e.args = the row).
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


def content() -> None:
    page_header(t('pw.title'), t('pw.desc'))

    def _copy_to_clipboard(value: str) -> None:
        ui.run_javascript('navigator.clipboard.writeText('
                          + json.dumps(value) + ')')
        notify(t('pw.copied'), type='positive')

    def _reveal(row: dict) -> None:
        """Reveal dialog: the ONLY place the plaintext password shows —
        loaded on demand, the table never carries secrets."""
        try:
            with get_session() as api:
                out = api.get(f"/passwords/{row['id']}/reveal")
        except Exception as exc:
            notify(str(getattr(exc, 'detail', exc)) or str(exc),
                   type='negative')
            return
        with ui_kit.dialog() as dlg, ui.column().classes('card gap-4 p-6') \
                .style('min-width: 420px; max-width: 520px'):
            ui.label(row['name']).classes('card-title')
            with ui.column().classes('w-full gap-1'):
                ui.label(t('pw.password')).classes('field-label')
                ui.label(out['password']).classes('text-sm') \
                    .style('font-family: monospace; '
                           'word-break: break-all; user-select: all;')
            with ui.row().classes('w-full justify-end gap-2'):
                ui_kit.button(t('common.close'), on_click=dlg.close) \
                    .props('no-caps').classes('button button-secondary')
                ui_kit.button(t('pw.copy'), icon='content_copy',
                          on_click=lambda: _copy_to_clipboard(out['password'])) \
                    .props('no-caps').classes('button button-primary')
        dlg.open()

    async def _delete(row: dict) -> None:
        ok = await confirm_dialog(
            t('pw.delete_confirm').format(name=row['name']),
            title=t('pw.delete'), danger=True)
        if not ok:
            return
        try:
            with get_session() as api:
                api.delete(f"/passwords/{row['id']}")
        except Exception as exc:
            notify(str(getattr(exc, 'detail', exc)) or str(exc),
                   type='negative')
            return
        notify(t('pw.deleted'), type='positive')
        table.refresh()

    def _entry_dialog(entry: dict | None) -> None:
        """Create (with auto-generation) / edit. The password field starts
        EMPTY on edit: sending it only when filled means an edit that
        touches just the name never re-saves the secret."""
        dlg = EditDialog(t('pw.edit') + ' — ' + entry['name']
                         if entry else t('pw.add'))
        name = dlg.text(t('pw.name'), entry['name'] if entry else '',
                        required=True)
        login = dlg.text(t('pw.login'), entry['login'] if entry else '')
        with dlg.field(t('pw.password'), hint=t('pw.generate_hint')):
            with ui.row().classes('w-full items-center gap-2 no-wrap'):
                # password=True is a CONSTRUCTOR feature of ui.input
                # (masked field + toggle button), not a Quasar prop; the
                # placeholder is also constructor-only (there is no
                # set_placeholder on Input — the v7.98 edit bug).
                pw = ui_kit.input(value='', password=True,
                              password_toggle_button=True,
                              placeholder=(t('pw.keep') if entry else None)) \
                    .props('outlined dense').classes('w-full')
                ui_kit.button(icon='casino',
                          on_click=lambda: pw.set_value(_generate_password())) \
                    .props('flat dense round').tooltip(t('pw.generate'))
        if entry is None:
            # SECRET required at CREATION only: an edit leaves it empty
            # on purpose (empty = keep the stored secret, placeholder).
            dlg.require(pw)
        description = dlg.text(t('pw.description'),
                               entry['description'] if entry else '')
        tenant = dlg.number(t('pw.tenant'),
                            entry.get('tenant_id') if entry else None,
                            min=1, step=1, hint=t('pw.tenant_hint'))

        def _save() -> None:
            # The password is required only at CREATION: on edit the
            # field starts EMPTY on purpose ("unchanged" = keep the
            # stored secret, it is not re-sent).
            if not name.value.strip() or (entry is None and not pw.value):
                notify(t('pw.missing'), type='warning')
                return
            # tenant_id rides on EVERY save (create and edit): the key's
            # PRESENCE re-links the entry server-side — emptying the
            # field clears the link, keeping it does nothing.
            payload = {'name': name.value.strip(),
                       'login': login.value.strip(),
                       'description': description.value or None,
                       'tenant_id': int(tenant.value)
                       if tenant.value is not None else None}
            try:
                with get_session() as api:
                    if entry:
                        # Only re-encrypt when a NEW password was typed:
                        # an empty field means "keep the stored secret"
                        # (sending password:'' would be a 422).
                        if pw.value:
                            payload['password'] = pw.value
                        api.put(f"/passwords/{entry['id']}", json=payload)
                    else:
                        payload['password'] = pw.value
                        api.post('/passwords', json=payload)
            except Exception as exc:
                notify(str(getattr(exc, 'detail', exc)) or str(exc),
                       type='negative')
                return
            dlg.close()
            notify(t('pw.saved'), type='positive')
            table.refresh()

        dlg.track(name, login, pw, description, tenant)
        dlg.footer(_save, save_label=None if entry else t('common.create'))
        dlg.open()

    with ui.element('div').classes('card w-full'):
        with ui.row().classes('w-full items-center justify-between gap-4 mb-4'):
            with ui.element('div').style('flex: 1; max-width: 360px;'):
                search = ui_kit.input(placeholder=t('pw.search')) \
                    .props('outlined dense clearable').classes('w-full')
                search.on_value_change(lambda _e: table.refresh())
            ui_kit.button(t('pw.add'), icon='add',
                      on_click=lambda: _entry_dialog(None)) \
                .props('no-caps').classes('button button-primary')

        @ui.refreshable
        def table() -> None:
            entries = _fetch_entries((search.value or '').strip())
            if not entries:
                with ui.column().classes('w-full items-center py-8 gap-2'):
                    ui_kit.icon('password', size='2rem').classes('text-muted')
                    ui.label(
                        t('pw.empty') if not (search.value or '').strip()
                        else t('pw.no_match')).classes('text-sm text-muted')
                return

            def _row_actions(e: dict) -> list[dict]:
                return [
                    {'event': 'reveal', 'icon': 'visibility',
                     'tip': t('pw.reveal')},
                    {'event': 'edit', 'icon': 'edit', 'tip': t('pw.edit')},
                    {'event': 'remove', 'icon': 'delete', 'color': 'negative',
                     'tip': t('pw.delete')},
                ]

            rows = [{
                'id': e['id'], 'name': e['name'], 'login': e['login'],
                'description': e['description'] or '',
                'tenant': e.get('tenant_id') or '',
                'updated': str(e['updated_at'])[:10],
                'actions': _row_actions(e),
            } for e in entries]
            columns = [
                {'name': 'name', 'label': t('pw.name'),
                 'field': 'name', 'align': 'left', 'sortable': True},
                {'name': 'login', 'label': t('pw.login'),
                 'field': 'login', 'align': 'left'},
                {'name': 'tenant', 'label': t('pw.tenant'),
                 'field': 'tenant', 'align': 'left'},
                {'name': 'description', 'label': t('pw.description'),
                 'field': 'description', 'align': 'left'},
                {'name': 'updated', 'label': t('pw.updated'),
                 'field': 'updated', 'align': 'left'},
                {'name': 'actions', 'label': '', 'field': 'actions'},
            ]
            tbl = ui_kit.table(columns=columns, rows=rows,
                           row_key='id').classes('w-full')
            tbl.add_slot('body-cell-actions', _ACTIONS_SLOT)
            # e.args = the row (see _ACTIONS_SLOT); the handlers are async
            # where they await (NiceGUI awaits async handlers).
            tbl.on('reveal', lambda e: _reveal(e.args))
            tbl.on('edit', lambda e: _entry_dialog(e.args))

            async def _on_remove(e) -> None:
                # A DIRECTLY-bound async handler receives the EVENT:
                # the row is e.args (the DCIM _delete_model pattern).
                await _delete(e.args)
            tbl.on('remove', _on_remove)

        table()

        # Live update (SSE signal pattern, cf. /dcim): vault_changed bumps
        # vault_refresh_counter in storage — FILTERED server-side by
        # user_id in events_client (the vault is personal: another user's
        # event never wakes this page). A second tab of the same user
        # sees creations/edits/deletions without touching anything.
        seen: dict = {'counter': None}

        def _watch_sse() -> None:
            counter = app.storage.user.get('vault_refresh_counter', 0)
            if counter != seen['counter']:
                seen['counter'] = counter
                table.refresh()

        debug_timer(0.5, _watch_sse, 'pw-sse')
