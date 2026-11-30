"""Identity providers page (admin): configure external OIDC sources (Keycloak).

CRUD over GET/POST/PATCH/DELETE /idps on the backend, plus a 'verify' action
that fetches the provider's discovery document. Client secrets are never
displayed after creation — the edit form only sends a new value when filled.
"""

from __future__ import annotations

from nicegui import app, ui

import ui_kit

from components.dialogs import confirm_dialog, info_dialog
from components.edit_dialog import EditDialog
from components.notifications import notify, notify_ongoing
from core.database import get_session
from models.enums import UserRole
from services.i18n import t

_ROLE_OPTIONS = [r.value for r in UserRole]


def _is_admin() -> bool:
    return app.storage.user.get('role') == UserRole.ADMIN.value


def content() -> None:
    """Providers tab of the /settings admin hub (no page header; guard in hub)."""

    @ui.refreshable
    def idps_table() -> None:
        with get_session() as api:
            idps = api.get('/idps')

        if not idps:
            with ui.column().classes('card w-full items-center gap-2 p-8'):
                ui_kit.icon('vpn_key_off', size='2rem').classes('text-muted')
                ui.label(t('idps.empty')).classes('text-muted')
            return

        with ui.column().classes('card w-full gap-0 p-0'):
            with ui.row().classes('w-full items-center px-4 py-3 label-text').style(
                'border-bottom: 1px solid var(--border, #e4e4e7);'
            ):
                ui.label(t('idps.col.name')).classes('flex-1')
                ui.label(t('idps.col.issuer')).style('width: 280px;')
                ui.label(t('idps.col.client_id')).style('width: 150px;')
                ui.label(t('idps.col.role')).style('width: 110px;')
                ui.label(t('idps.col.options')).style('width: 190px;')
                ui.label('').style('width: 150px;')

            for i in idps:
                with ui.row().classes('w-full items-center px-4 py-3 no-wrap').style(
                    'border-bottom: 1px solid var(--border, #f4f4f5);'
                ):
                    with ui.column().classes('flex-1 gap-1 min-w-0'):
                        ui.label(i['name']).classes('truncate').style('font-weight: 500;')
                        with ui.element('span').classes(
                            'badge ' + ('badge-success' if i['enabled'] else 'badge-danger')
                        ).style('gap: 4px;'):
                            ui_kit.icon('check_circle' if i['enabled'] else 'block', size='0.9rem')
                            ui.label(t('idps.enable') if i['enabled'] else t('idps.disabled'))

                    ui.label(i['issuer_url']).classes('text-xs text-muted truncate').style(
                        'width: 280px; font-family: monospace;')
                    ui.label(i['client_id']).classes('text-xs text-muted truncate').style(
                        'width: 150px; font-family: monospace;')
                    ui.label(i['default_role']).classes('text-xs').style('width: 110px;')

                    with ui.column().classes('gap-0').style('width: 190px;'):
                        ui.label('JIT provisioning: on' if i['auto_create_users']
                                 else 'JIT provisioning: off').classes('text-xs text-muted')

                    idp_id = i['id']
                    name = i['name']

                    async def _toggle(item: dict = i) -> None:
                        try:
                            with get_session() as api:
                                api.patch(f"/idps/{item['id']}", json={'enabled': not item['enabled']})
                        except Exception as exc:
                            from components.elevation import handle_write_error
                            if handle_write_error(exc):
                                return
                            await info_dialog(str(getattr(exc, 'detail', exc)), title=t('idps.not_possible'), danger=True)
                            return
                        notify(t('idps.toggle_msg').format(
                               name=item['name'],
                               state=t('idps.enable') if not item['enabled'] else t('idps.disabled')),
                               type='warning')
                        idps_table.refresh()

                    async def _verify(item: dict = i) -> None:
                        handle = notify_ongoing(
                            t('idps.verifying').format(name=item['name']))
                        try:
                            with get_session() as api:
                                result = api.get(f"/idps/{item['id']}/verify")
                        except Exception as exc:
                            from components.elevation import handle_write_error
                            if handle_write_error(exc):
                                return
                            handle.dismiss()
                            await info_dialog(str(getattr(exc, 'detail', exc)),
                                              title=t('idps.verify_fail'), danger=True)
                            return
                        handle.dismiss()
                        await info_dialog(
                            t('idps.verify_ok').format(ep=result.get('token_endpoint')),
                            title=t('idps.reachable').format(name=item['name']))

                    async def _delete(item: dict = i) -> None:
                        confirmed = await confirm_dialog(
                            t('idps.delete_confirm').format(name=item['name']),
                            title=t('idps.delete_title'), danger=True)
                        if not confirmed:
                            return
                        try:
                            with get_session() as api:
                                api.delete(f"/idps/{item['id']}")
                        except Exception as exc:
                            from components.elevation import handle_write_error
                            if handle_write_error(exc):
                                return
                            await info_dialog(str(getattr(exc, 'detail', exc)), title=t('idps.not_possible'), danger=True)
                            return
                        notify(t('idps.deleted_msg').format(name=item['name']), type='warning')
                        idps_table.refresh()

                    async def _edit(item: dict = i) -> None:
                        await _edit_dialog(item)

                    with ui.row().classes('items-center gap-1').style('width: 150px;'):
                        ui_kit.button(icon='power_settings_new', on_click=_toggle) \
                            .props('flat dense round').tooltip(
                                t('idps.tip.disable') if i['enabled'] else t('idps.tip.enable'))
                        ui_kit.button(icon='health_and_safety', on_click=_verify) \
                            .props('flat dense round color=info').tooltip(t('idps.tip.verify'))
                        ui_kit.button(icon='edit', on_click=_edit) \
                            .props('flat dense round').tooltip(t('idps.tip.edit'))
                        ui_kit.button(icon='delete', on_click=_delete) \
                            .props('flat dense round color=negative').tooltip(t('idps.tip.delete'))

    async def _edit_dialog(item: dict) -> None:
        dlg = EditDialog(t('idps.edit_title') + f" '{item['name']}'",
                         width='min-width: 520px; max-width: 640px')
        name = dlg.text(t('idps.f_name'), item['name'],
                        placeholder='Corp Keycloak', required=True)
        issuer = dlg.text(
            t('idps.f_issuer'), item['issuer_url'],
            placeholder='https://keycloak.example/realms/myrealm',
            required=True) \
            .style('font-family: monospace;')
        client_id = dlg.text(t('idps.f_client_id'), item['client_id'],
                             placeholder='infrastructures',
                             required=True) \
            .style('font-family: monospace;')
        # password toggle is a CONSTRUCTOR feature of ui.input (appended
        # slot + focus handling), not a Quasar prop: no builder for it.
        with dlg.field(t('idps.f_secret_keep')):
            client_secret = ui_kit.input(password=True,
                                     password_toggle_button=True,
                                     placeholder='unchanged') \
                .props('outlined dense').classes('w-full')
        default_role = dlg.select(t('idps.f_role'), _ROLE_OPTIONS,
                                  item['default_role'])
        with dlg.card:
            auto_create = ui_kit.switch(t('idps.jit'),
                                    value=item['auto_create_users'])
            enabled = ui_kit.switch('Enabled — show the button on the login page',
                                value=item['enabled'])
        # Save stays greyed until a field really differs from the item.
        dlg.track(name, issuer, client_id, client_secret, default_role,
                  auto_create, enabled)

        async def _save() -> None:
            payload: dict = {}
            if name.value.strip() and name.value != item['name']:
                payload['name'] = name.value.strip()
            if issuer.value.strip() and issuer.value != item['issuer_url']:
                payload['issuer_url'] = issuer.value.strip()
            if client_id.value.strip() and client_id.value != item['client_id']:
                payload['client_id'] = client_id.value.strip()
            if client_secret.value:
                payload['client_secret'] = client_secret.value
            if default_role.value != item['default_role']:
                payload['default_role'] = default_role.value
            if auto_create.value != item['auto_create_users']:
                payload['auto_create_users'] = auto_create.value
            if enabled.value != item['enabled']:
                payload['enabled'] = enabled.value
            if not payload:
                dlg.close()
                return
            try:
                with get_session() as api:
                    api.patch(f"/idps/{item['id']}", json=payload)
            except Exception as exc:
                from components.elevation import handle_write_error
                if handle_write_error(exc):
                    return
                await info_dialog(str(getattr(exc, 'detail', exc)), title=t('idps.not_possible'), danger=True)
                return
            notify(t('idps.saved'), type='positive')
            dlg.close()
            idps_table.refresh()

        dlg.footer(_save)
        dlg.open()

    # -- creation dialog (same pattern as the users tab) ----------------------
    def _open_create_dialog() -> None:
        dlg = EditDialog(t('idps.add_title'), t('idps.add_desc'))
        f_name = dlg.text(t('idps.f_name'), placeholder='Corp Keycloak',
                          required=True)
        f_issuer = dlg.text(
            t('idps.f_issuer'),
            placeholder='https://keycloak.example/realms/myrealm',
            required=True) \
            .style('font-family: monospace;')
        f_client = dlg.text(t('idps.f_client_id'),
                            placeholder='infrastructures',
                            required=True) \
            .style('font-family: monospace;')
        with dlg.field(t('idps.f_secret')):
            f_secret = ui_kit.input(password=True, password_toggle_button=True,
                                placeholder='••••••••') \
                .props('outlined dense').classes('w-full')
        dlg.require(f_secret)
        f_role = dlg.select(t('idps.f_role'), _ROLE_OPTIONS, 'user')
        with dlg.card:
            ui.label(t('idps.tip')
                     + '/auth/oidc/callback (frontend base URL)') \
                .classes('text-xs text-muted')
            f_jit = ui_kit.switch(t('idps.jit'), value=True)
        # Creation: the button greys until the user actually fills the form.
        dlg.track(f_name, f_issuer, f_client, f_secret, f_role, f_jit)

        async def create() -> None:
            payload = {
                'name': f_name.value.strip(),
                'issuer_url': f_issuer.value.strip(),
                'client_id': f_client.value.strip(),
                'client_secret': f_secret.value,
                'default_role': f_role.value,
                'auto_create_users': f_jit.value,
                'enabled': True,
            }
            if not all([payload['name'], payload['issuer_url'],
                        payload['client_id'], payload['client_secret']]):
                notify(t('idps.required'), type='warning')
                return
            try:
                with get_session() as api:
                    api.post('/idps', json=payload)
            except Exception as exc:
                from components.elevation import handle_write_error
                if handle_write_error(exc):
                    return
                await info_dialog(str(getattr(exc, 'detail', exc)),
                                  title=t('idps.not_possible'), danger=True)
                return
            notify(t('idps.created_msg').format(name=payload['name']), type='positive')
            dlg.close()
            idps_table.refresh()

        dlg.footer(create, save_label=t('common.create'))
        dlg.open()

    # Add-provider button above the table, like the users tab
    with ui.row().classes('w-full justify-end mb-3'):
        ui_kit.button(t('idps.add'), icon='add', on_click=_open_create_dialog) \
            .classes('button button-primary')

    idps_table()
