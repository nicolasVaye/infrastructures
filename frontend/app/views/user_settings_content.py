"""Account settings page: profile, avatar, language and password management."""

from __future__ import annotations

import base64
import logging

from nicegui import app, ui

import ui_kit

from components.notifications import notify
from components.dropzone import dropzone
from components.password_form import PasswordChangeForm
from core.database import get_session
from core.security import current_user
from models.audit import AuditAction
from services import i18n
from services.audit_service import record as audit_record
from services.i18n import LANGUAGES, current_language, set_language, t
from services.user_service import UserService

logger = logging.getLogger(__name__)

_MAX_AVATAR_BYTES = 2_000_000


def content() -> None:
    user = current_user()
    if user is None:
        ui.navigate.to('/login')
        return

    user_id = user.id

    # Page header with language selector top-right
    with ui.row().classes('w-full items-start justify-between gap-4 mt-4 mb-2 no-wrap'):
        with ui.column().classes('gap-1 min-w-0'):
            i18n.bind(ui.label(t('settings.title')).classes('page-title'), 'settings.title')
            i18n.bind(ui.label(t('settings.subtitle')).classes('text-sm text-muted'), 'settings.subtitle')

    ui.element('div').classes('divider mb-4')

    # Profile & security, side by side
    # items-stretch (not items-start): the two cards of a row share the
    # height of the tallest — with the admin-only 2FA section inside the
    # Security card, the Profile card grows to match and the row stays
    # aligned instead of leaving a hole under the shorter card.
    with ui.element('div').classes('grid grid-cols-1 lg:grid-cols-2 gap-6 w-full items-stretch'):

        # Profile & avatar
        with ui.element('div').classes('card w-full'):
            with ui.column().classes('gap-1 w-full'):
                i18n.bind(ui.label(t('settings.profile')).classes('card-title'), 'settings.profile')
                i18n.bind(ui.label(t('settings.profile_desc')).classes('card-description'), 'settings.profile_desc')

            @ui.refreshable
            def avatar_view() -> None:
                # Preview: the PENDING avatar (local data URL, uncommitted) if
                # any; otherwise the SAVED avatar, served from the database
                # via GET /avatar (nothing image-sized lives in the cookie —
                # only the version counter used as cache-buster).
                pending = _avatar['pending']
                if pending:            # new image chosen locally
                    src = pending
                elif pending == '' or not app.storage.user.get('has_avatar'):
                    src = None         # removal pending, or no avatar saved
                else:
                    src = f"/avatar?v={app.storage.user.get('avatar_version', 0)}"
                if src:
                    ui.image(src).style(
                        'width: 88px; height: 88px; border-radius: 9999px; object-fit: cover;'
                    )
                else:
                    initial = ((user.display_name or user.username)[:1].upper()) \
                        if user else '?'
                    with ui.element('div').classes(
                        'flex items-center justify-center rounded-full'
                    ).style(
                        'width: 88px; height: 88px; background: var(--secondary); color: var(--fg); '
                        'font-weight: 600; font-size: 1.75rem; flex-shrink: 0;'
                    ):
                        ui.label(initial)

            # Pending (uncommitted) profile state: the saved values come from
            # the session snapshot; upload/remove/edit only touch the pending
            # state until "Save changes" is clicked.
            _avatar = {
                'pending': None,   # None = unchanged; data URL = new; '' = remove
            }

            async def _on_upload(e) -> None:
                # NiceGUI >= 2.24 exposes `e.file` (async read, content_type,
                # size); older versions exposed `e.content`/`e.type`.
                f = getattr(e, 'file', None)
                if f is not None:
                    # `size` may be a method or a property depending on the
                    # NiceGUI version — normalize before comparing.
                    size = f.size() if callable(f.size) else f.size
                    if size > _MAX_AVATAR_BYTES:
                        notify(t('settings.image_too_large'), type='negative')
                        return
                    raw = await f.read()
                    mime = f.content_type or ''
                else:
                    raw = e.content.read()
                    if len(raw) > _MAX_AVATAR_BYTES:
                        notify(t('settings.image_too_large'), type='negative')
                        return
                    mime = getattr(e, 'type', None) or ''
                # Only PNG and JPEG are accepted — GIF & co. are rejected with
                # an explicit message, even though the dropzone filters them
                # client-side (server-side is the source of truth).
                if mime not in ('image/png', 'image/jpeg'):
                    notify(t('settings.image_bad_format'), type='negative')
                    return
                _avatar['pending'] = f'data:{mime};base64,' + base64.b64encode(raw).decode()
                avatar_view.refresh()
                _sync_save()

            def _remove_avatar() -> None:
                # Preview-only: mark the avatar as "to be removed". The DB is
                # only touched when Save changes is clicked.
                _avatar['pending'] = ''  # '' = remove marker
                avatar_view.refresh()
                _sync_save()

            with ui.row().classes('items-start gap-5 w-full no-wrap mt-4'):
                with ui.column().classes('items-center gap-2 flex-shrink-0'):
                    avatar_view()
                    i18n.bind(
                        ui_kit.button(t('settings.remove_photo'), icon='delete', on_click=_remove_avatar)
                        .props('flat no-caps').classes('button button-ghost button-sm'),
                        'settings.remove_photo',
                    )
                with ui.column().classes('flex-1 min-w-0 gap-0'):
                    dropzone(on_upload=_on_upload, max_file_size=_MAX_AVATAR_BYTES,
                             accept='.png,.jpg,.jpeg')

            ui.element('div').classes('divider')

            with ui.element('div').classes('w-full'):
                i18n.bind(ui.label(t('settings.username')).classes('field-label'), 'settings.username')
                ui_kit.input(value=user.username).props('outlined dense readonly').classes('w-full')

            with ui.element('div').classes('w-full mt-4'):
                i18n.bind(ui.label(t('settings.display_name')).classes('field-label'), 'settings.display_name')
                display_name = ui_kit.input(value=user.display_name or '') \
                    .props('outlined dense').classes('w-full')

            with ui.element('div').classes('w-full mt-4'):
                i18n.bind(ui.label(t('settings.email')).classes('field-label'), 'settings.email')
                email = ui_kit.input(value=user.email or '') \
                    .props('outlined dense type=email').classes('w-full')

            # Dirty tracking: the save button is disabled until a field
            # actually differs from its initial (saved) value.
            _initial = {
                'display_name': (user.display_name or ''),
                'email': (user.email or ''),
            }

            def _sync_save() -> None:
                dirty = (
                    (display_name.value or '').strip() != _initial['display_name'].strip()
                    or (email.value or '').strip() != _initial['email'].strip()
                    # avatar pending: None = unchanged, '' = removal pending
                    or _avatar['pending'] is not None
                )
                (save_btn.enable if dirty else save_btn.disable)()
                # Clear changes only makes sense when there IS something to
                # discard: keep it in sync with the same dirty state.
                (clear_btn.enable if dirty else clear_btn.disable)()

            def _clear_changes() -> None:
                """Discard every pending edit and restore the saved values."""
                display_name.value = _initial['display_name']
                email.value = _initial['email']
                _avatar['pending'] = None
                avatar_view.refresh()
                _sync_save()
                notify(t('settings.changes_cleared'), type='info')

            def _save_profile() -> None:
                try:
                    with get_session() as session:
                        updated = UserService(session).update_profile(
                            user_id, email=email.value, display_name=display_name.value,
                            avatar=_avatar['pending'],
                        )
                except ValueError as exc:
                    notify(str(exc), type='negative')
                    return
                # Reflect the change in the shared session snapshot so the
                # header/account widgets (which read app.storage.user) show
                # the new values without a re-login.
                if updated:
                    app.storage.user['display_name'] = updated.get('display_name')
                    app.storage.user['email'] = updated.get('email')
                    # Never store the avatar image in the session cookie:
                    # just the flag + a bumped version, so /avatar URLs (and
                    # the cache) pick up the new image.
                    app.storage.user['has_avatar'] = bool(updated.get('has_avatar'))
                    app.storage.user['avatar_version'] = \
                        app.storage.user.get('avatar_version', 0) + 1
                    _initial['display_name'] = (updated.get('display_name') or '')
                    _initial['email'] = (updated.get('email') or '')
                _avatar['pending'] = None
                avatar_view.refresh()
                _sync_save()
                # -- Live header update, no page reload needed --------------
                # Bump the shared profile version: every tab of this browser
                # sees the new value in app.storage.user and its header timer
                # re-renders (see header.py). This tab refreshes directly.
                app.storage.user['profile_version'] = \
                    app.storage.user.get('profile_version', 0) + 1
                app.storage.client['profile_version_seen'] = \
                    app.storage.user['profile_version']
                refresh_header = app.storage.client.get('header_account_refresh')
                if refresh_header is not None:
                    refresh_header()
                audit_record(AuditAction.PROFILE_UPDATED)
                notify(t('settings.saved'), type='positive')

            with ui.element('div').classes('card-footer justify-end gap-2'):
                clear_btn = i18n.bind(
                    ui_kit.button(t('settings.clear_changes'), icon='restart_alt',
                              on_click=_clear_changes)
                    .props('no-caps outline').classes('button button-ghost'),
                    'settings.clear_changes',
                )
                clear_btn.disable()
                save_btn = i18n.bind(
                    ui_kit.button(t('settings.save'), icon='save', on_click=_save_profile)
                    .props('no-caps').classes('button button-primary'),
                    'settings.save',
                )
                save_btn.disable()

            display_name.on_value_change(lambda _e: _sync_save())
            email.on_value_change(lambda _e: _sync_save())

        # Security (password change)
        with ui.element('div').classes('card w-full'):
            with ui.column().classes('gap-1 w-full'):
                i18n.bind(ui.label(t('settings.security')).classes('card-title'), 'settings.security')
                i18n.bind(ui.label(t('settings.security_desc')).classes('card-description'), 'settings.security_desc')

            # Federated account: no local password exists (nor should one be
            # created) — the password is managed by the identity provider.
            if app.storage.user.get('auth_provider', 'local') != 'local':
                with ui.element('div').classes(
                    'w-full p-2').style('background: var(--faint); border-radius: 6px;'):
                    with ui.row().classes('items-center gap-2'):
                        ui_kit.icon('vpn_key', size='0.9rem').classes('text-muted')
                        i18n.bind(ui.label(t('settings.federated_pw')).classes('text-sm'),
                                  'settings.federated_pw')
                    i18n.bind(ui.label(t('settings.federated_pw_desc')).classes(
                        'text-xs text-muted mt-1'), 'settings.federated_pw_desc')
                # with ui.row().classes('w-full justify-end mt-2'):
                #     i18n.bind(ui_kit.button(t('settings.change_pw_provider'), icon='open_in_new',
                #               on_click=lambda: ui.navigate.to('/login'))
                #               .props('no-caps outline').classes('button button-outline'),
                #               'settings.change_pw_provider')

            else:
                def _sync_button() -> None:
                    (update_btn.enable if form.is_valid() else update_btn.disable)()

                async def _update_password() -> None:
                    if not form.is_valid():
                        notify(t('settings.password_not_met'), type='warning')
                        return
                    try:
                        with get_session() as session:
                            UserService(session).change_password(user_id, form.new_pw.value)
                    except ValueError as exc:
                        notify(str(exc), type='negative')
                        return
                    app.storage.user['must_change_password'] = False
                    form.reset()
                    update_btn.disable()
                    audit_record(AuditAction.PASSWORD_CHANGED)
                    notify(t('settings.password_updated'), type='positive')

                with ui.column().classes('w-full mt-2'):
                    form = PasswordChangeForm(
                        new_label_key='settings.new_password',
                        confirm_label_key='settings.confirm_password',
                        on_change=_sync_button,
                        on_submit=_update_password,
                    )

                with ui.element('div').classes('card-footer justify-end'):
                    update_btn = i18n.bind(
                        ui_kit.button(t('settings.update_password'), icon='lock_reset',
                                  on_click=_update_password)
                        .props('no-caps').classes('button button-primary'),
                        'settings.update_password',
                    )
                    update_btn.disable()

            # Two-factor authentication (admins): TOTP enrollment + the time-
            # limited admin elevation it enables (see components/elevation.py).
            # 2FA is a SECURITY measure: it stays INSIDE the Security card —
            # the grid above is items-stretch, so the Profile card grows to
            # the same height and both cards stay aligned.
            if user.role == 'admin':
                ui.element('div').classes('divider mt-6 mb-4')
                with ui.column().classes('gap-1 w-full'):
                    i18n.bind(ui.label(t('twofa.title')).classes('card-title'), 'twofa.title')
                    i18n.bind(ui.label(t('twofa.desc')).classes('text-xs text-muted'), 'twofa.desc')

                @ui.refreshable
                def twofa_view() -> None:
                    try:
                        with get_session() as session:
                            state = session.get('/auth/elevation')
                    except Exception:
                        state = None
                    enabled = bool(state and state.get('enabled'))
                    with ui.row().classes('items-center gap-2 mt-5'):
                        i18n.bind(ui.label(t('twofa.status')).classes('field-label'), 'twofa.status')
                        # span.badge, NOT ui_kit.badge(): QBadge adds bg-primary,
                        # which wins the cascade over the design-system
                        # .badge-warning/.badge-success backgrounds (black
                        # fill instead of the colored pill).
                        with ui.element('span').classes(
                                'badge ' + ('badge-success' if enabled
                                            else 'badge-warning')):
                            ui.label(t('twofa.on') if enabled else t('twofa.off'))

                    def _open_setup() -> None:
                        """Setup dialog: the secret is shown ONCE with the
                        otpauth URI; a live code confirms the enrollment
                        (which also elevates this session right away)."""
                        try:
                            with get_session() as session:
                                out = session.post('/auth/2fa/setup')
                        except Exception as exc:
                            notify(str(getattr(exc, 'detail', exc)), type='negative')
                            return
                        from components.edit_dialog import EditDialog
                        dlg = EditDialog(t('twofa.setup'),
                                         description=t('twofa.setup_hint'))
                        # Scannable QR of the standard otpauth:// URI
                        # (any authenticator app), then the secret for
                        # manual entry.
                        import io as _io

                        import qrcode
                        import qrcode.image.svg
                        _img = qrcode.make(out['uri'],
                                           image_factory=qrcode.image.svg
                                           .SvgPathImage)
                        _buf = _io.BytesIO()
                        _img.save(_buf)
                        # INSIDE the dialog card: a bare `with ui.element(...)`
                        # here would render in the CALLER's context (the
                        # twofa_view refreshable) and every open/cancel cycle
                        # would stack another QR in the card.
                        with dlg.card:
                            with ui.element('div').classes(
                                    'w-full flex justify-center').style(
                                    'background:white; padding:8px; '
                                    'border-radius:8px; '
                                    'width:fit-content; margin:0 auto;'):
                                ui.html(_buf.getvalue().decode()
                                        .replace('width="33mm"', 'width="176px"')
                                        .replace('height="33mm"', 'height="176px"'))
                        with dlg.field(t('twofa.secret')):
                            ui.label(out['secret']).classes('text-xs text-muted') \
                                .style('word-break:break-all')
                        with dlg.field(t('twofa.uri')):
                            ui.label(out['uri']).classes('text-xs text-muted') \
                                .style('word-break:break-all')
                        code = dlg.text(t('twofa.code'))

                        def _enable() -> None:
                            try:
                                with get_session() as session:
                                    session.post('/auth/2fa/enable',
                                                 json={'code': code.value})
                            except Exception as exc:
                                detail = str(getattr(exc, 'detail', exc))
                                # 422 = the code failed the API's format
                                # validation before the TOTP check (detail
                                # is then the raw pydantic error list) —
                                # same localized toast, never the raw error.
                                bad_code = ('Invalid code' in detail
                                            or getattr(exc, 'status_code', None) == 422)
                                notify(t('twofa.invalid_code')
                                       if bad_code else detail,
                                       type='negative')
                                return
                            notify(t('twofa.enabled_ok'), type='positive')
                            dlg.close()
                            twofa_view.refresh()
                            # Repaint the header gauge + dropdown entry at
                            # once: refresh() detects the enabled flip and
                            # re-renders account_widget (the 10 s poll
                            # would catch it too, but later).
                            from components import elevation as _elev
                            _elev.refresh()

                        dlg.track(code)
                        dlg.footer(_enable, save_label=t('twofa.enable'))
                        dlg.open()

                    def _open_disable() -> None:
                        from components.edit_dialog import EditDialog
                        dlg = EditDialog(t('twofa.disable'))
                        code = dlg.text(t('twofa.code'), required=True)

                        def _disable() -> None:
                            try:
                                with get_session() as session:
                                    session.post('/auth/2fa/disable',
                                                 json={'code': code.value})
                            except Exception as exc:
                                detail = str(getattr(exc, 'detail', exc))
                                # 422 = the code failed the API's format
                                # validation before the TOTP check (detail
                                # is then the raw pydantic error list) —
                                # same localized toast, never the raw error.
                                bad_code = ('Invalid code' in detail
                                            or getattr(exc, 'status_code', None) == 422)
                                notify(t('twofa.invalid_code')
                                       if bad_code else detail,
                                       type='negative')
                                return
                            notify(t('twofa.disabled_ok'), type='positive')
                            dlg.close()
                            twofa_view.refresh()
                            # Repaint the header gauge + dropdown entry at
                            # once: refresh() detects the enabled flip and
                            # re-renders account_widget (the 10 s poll
                            # would catch it too, but later).
                            from components import elevation as _elev
                            _elev.refresh()

                        dlg.track(code)
                        dlg.footer(_disable, save_label=t('twofa.disable'))
                        dlg.open()

                    with ui.element('div').classes('card-footer justify-end'):
                        if enabled:
                            ui_kit.button(t('twofa.disable'), icon='lock_open',
                                      on_click=_open_disable) \
                                .props('no-caps').classes('button button-secondary')
                        else:
                            ui_kit.button(t('twofa.setup'), icon='phonelink_lock',
                                      on_click=_open_setup) \
                                .props('no-caps').classes('button button-primary')

                twofa_view()

        # Preferences: language and theme, both persisted per user
        with ui.element('div').classes('card w-full'):
            with ui.column().classes('gap-1 w-full'):
                i18n.bind(ui.label(t('settings.preferences')).classes('card-title'), 'settings.preferences')
                i18n.bind(ui.label(t('settings.preferences_desc')).classes('card-description'), 'settings.preferences_desc')

            def _on_language(e) -> None:
                set_language(e.value)
                audit_record(AuditAction.LANGUAGE_CHANGED, details=e.value)
                notify(t('settings.language_saved'), type='positive')

            with ui.element('div').classes('w-full'):
                i18n.bind(ui.label(t('language.label')).classes('field-label'), 'language.label')
                ui_kit.select(options=LANGUAGES, value=current_language(), on_change=_on_language) \
                    .props('outlined dense').classes('w-full').style('max-width: 320px;')

            def _on_theme(e) -> None:
                from services import theme as theme_service
                theme = e.value
                # Apply immediately (Quasar dark mode + color palette)…
                app.storage.user['theme'] = theme
                theme_service.apply(theme)
                # …persist on the account…
                with get_session() as session:
                    UserService(session).set_theme(user_id, theme)
                audit_record(AuditAction.THEME_CHANGED, details=theme)
                notify(t('settings.theme_saved'), type='positive')
                # …then reload: charts bake their colors in at render time,
                # a fresh page is the only way to rebuild them correctly.
                ui.run_javascript('setTimeout(() => window.location.reload(), 600)')

            with ui.element('div').classes('w-full mt-4'):
                i18n.bind(ui.label(t('settings.theme')).classes('field-label'), 'settings.theme')
                ui_kit.select(
                    options={'light': t('settings.theme_light'), 'dark': t('settings.theme_dark')},
                    value=app.storage.user.get('theme', 'light'),
                    on_change=_on_theme,
                ).props('outlined dense').classes('w-full').style('max-width: 320px;')
