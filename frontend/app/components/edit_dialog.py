"""Uniform edit-dialog template (design-system recipe).

Every edit dialog in the app renders the same shell: a ``card`` with a
``card-title`` (+ optional ``card-description``), one ``field()`` per
input — the label ABOVE the control with the ``field-label`` class, like
the operational pages (/settings, /account) — and a right-aligned action
row with the same Cancel (outline) / Save (primary) pair everywhere.

Dirty tracking: register the value controls with ``track()`` and the
Save button stays GREYED until at least one control differs from its
initial value (captured at registration time). Every object
create/edit dialog must use this shell (cf. idps/dcim).

Usage:

    def _edit_thing(thing: dict | None) -> None:
        dlg = EditDialog(t('dcim.site.edit') if thing else t('dcim.site.add'))
        with dlg.field(t('dcim.col.name')):
            name = ui_kit.input(value=thing['name'] if thing else '') \\
                .props('outlined dense').classes('w-full')
        ...
        def _save():
            ...
        dlg.footer(_save)
        dlg.open()
"""

from __future__ import annotations

from contextlib import contextmanager

from nicegui import ui

import ui_kit

from services.i18n import t


class EditDialog:
    """Design-system edit-dialog shell; see the module docstring."""

    def __init__(self, title: str, description: str | None = None,
                 width: str = 'min-width: 460px; max-width: 640px') -> None:
        # Dialogs are usually OPENED from a table row's click context, i.e.
        # inside a @ui.refreshable container. NiceGUI's Dialog attaches a
        # weakref canary to its CREATION context: when the container is
        # cleared (30s poll, SSE refresh) the canary is GC'd and the dialog
        # DELETES ITSELF — even after move() — the "popups close by
        # themselves" bug. Creating the dialog INSIDE a stable anchor (any
        # page that registers 'dialog_anchor', see dcim_content) puts the
        # canary out of the refreshables' reach and keeps open dialogs open.
        import contextlib
        from nicegui import app
        self._tracked: list = []   # (control, initial value) — see track()
        self._required: list = []  # (control, red error label) — see require()
        self._field_column = None   # last field()'s column — see field()
        self._save_btn = None
        self._focus_el = None       # control focused on open() — see focus_on_open()
        anchor = app.storage.client.get('dialog_anchor')
        with (anchor if anchor is not None else contextlib.nullcontext()):
            self._dialog = ui_kit.dialog()
            with self._dialog, ui.column().classes(
                    'card w-full gap-4 p-6').style(width):
                with ui.column().classes('gap-1'):
                    ui.label(title).classes('card-title')
                    if description:
                        ui.label(description).classes('card-description')
                # Fields and footer render here via field()/footer():
                # NiceGUI's element stack is re-entered by `with self.card:`.
                self.card = ui.column().classes('w-full gap-4')

    @contextmanager
    def field(self, label: str, hint: str | None = None):
        """One labeled field row: the label ABOVE the control (field-label),
        an optional muted hint below it, and the caller's control inside."""
        with self.card:
            with ui.column().classes('w-full gap-1') as col:
                self._field_column = col   # require() re-enters it
                ui.label(label).classes('field-label')
                if hint:
                    ui.label(hint).classes('text-xs text-muted')
                yield

    # -- required-field validation -----------------------------------------
    # The backend rejects a missing required id with a RAW pydantic error
    # ("L'opération a échoué [{'type': 'int_type', ...}]" — unreadable for
    # a user). The dialog validates BEFORE the save instead: a small red
    # label appears under every empty required field (and hides as soon
    # as the field is filled) and the save is simply not sent.

    @staticmethod
    def _is_empty(value) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, tuple, set)):
            return not value
        return False

    def require(self, *controls, message: str | None = None) -> None:
        """Mark controls as required; call right after creating them (the
        red label is inserted in the LAST field()'s column). """
        for control in controls:
            error = None
            if self._field_column is not None:
                with self._field_column:
                    error = ui.label(message or t('common.required_field')) \
                        .style('color:#ef4444;font-size:0.72rem;') \
                        .classes('field-error')
                    error.set_visibility(False)
            self._required.append((control, error))
            control.on_value_change(lambda _e: self._required_refresh())

    def _required_refresh(self) -> None:
        for control, error in self._required:
            if error is not None:
                error.set_visibility(self._is_empty(control.value))

    def validate(self) -> bool:
        """False when at least one required control is empty — the red
        labels under the offending fields are (re)shown."""
        self._required_refresh()
        return all(not self._is_empty(c.value)
                   for c, _e in self._required)

    # -- typed field builders ------------------------------------------------
    # The per-dialog boilerplate ("label + input/number/select with
    # outlined dense + w-full") existed in 50+ hand-written copies; these
    # builders make the look impossible to get wrong and migrate the
    # dialogs field by field.

    def text(self, label: str, value: str = '', hint: str | None = None,
             props: str = 'outlined dense', placeholder: str | None = None,
             required: bool = False, testid: str | None = None):
        with self.field(label, hint=hint):
            control = ui_kit.input(value=value, placeholder=placeholder,
                                   testid=testid) \
                .props(props).classes('w-full')
        if required:
            self.require(control)
        return control

    def number(self, label: str, value=None, hint: str | None = None,
               min=None, max=None, step=None,
               props: str = 'outlined dense', required: bool = False,
               testid: str | None = None):
        # Table rows often carry a DISPLAY placeholder ('—') in place of a
        # missing value; ui.number(value='—') raises ValueError (int('—')).
        # Coerce anything non-numeric to None — a placeholder is never a number.
        if value is not None and not isinstance(value, (int, float)):
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = None
        with self.field(label, hint=hint):
            control = ui_kit.tag(ui.number(value=value, min=min, max=max,
                                           step=step), testid=testid) \
                .props(props).classes('w-full')
        if required:
            self.require(control)
        return control

    def select(self, label: str, options, value=...,
               hint: str | None = None, props: str = 'outlined dense',
               required: bool = False, testid: str | None = None):
        with self.field(label, hint=hint):
            kwargs = {} if value is ... else {'value': value}
            if testid:
                kwargs['testid'] = testid
            control = ui_kit.select(options=options,
                                **kwargs).props(props).classes('w-full')
        if required:
            self.require(control)
        return control

    def track(self, *controls, initial=None) -> None:
        """Register value controls whose changes drive the Save button.
        The button stays DISABLED (greyed) until at least one control
        differs from its initial value — captured from the control itself
        at registration time, or from ``initial`` (a single value for all
        controls, or a list matching ``controls``). Every value element
        of the form must be registered: input/number/select/switch/
        toggle/checkbox all expose on_value_change and .value."""
        for i, control in enumerate(controls):
            if isinstance(initial, (list, tuple)):
                init = initial[i]
            elif initial is not None:
                init = initial
            else:
                init = control.value
            self._tracked.append((control, init))
            control.on_value_change(lambda _e: self._sync_save())

    def _sync_save(self) -> None:
        """Grey the Save button while the form is pristine. Only applies
        when at least one control is tracked: dialogs without value
        fields (uploads, photo pickers) keep their Save always enabled."""
        if self._save_btn is None or not self._tracked:
            return
        dirty = any(control.value != init for control, init in self._tracked)
        (self._save_btn.enable if dirty else self._save_btn.disable)()

    def footer(self, on_save, save_label: str | None = None,
               extra_buttons: list | None = None) -> ui.button:
        """Bottom-right action row (the IdP dialog pattern): Cancel
        (outline) then Save (primary). ``extra_buttons`` (rendered before
        Cancel) allows e.g. a Delete. The Save button is DISABLED until a
        tracked control changes (see track()); returns it anyway so
        callers with custom logic can still act on it."""
        with self.card:
            with ui.row().classes('w-full justify-end gap-2'):
                for render in extra_buttons or []:
                    render()
                ui_kit.button(t('common.cancel'), on_click=self.close) \
                    .props('no-caps').classes('button button-outline')
                def _validated_save():
                    # Required fields first: red labels + NO API call —
                    # the raw pydantic int_type error must never surface.
                    if not self.validate():
                        return
                    # RETURN the result: NiceGUI only schedules an async
                    # on_save when its coroutine is returned to the handler
                    # loop (should_await). A bare on_save() call drops the
                    # coroutine — "never awaited", the click does nothing.
                    return on_save()

                save = ui_kit.button(save_label or t('common.save'),
                                 on_click=_validated_save) \
                    .props('no-caps').classes('button button-primary')
        self._save_btn = save
        self._sync_save()
        return save

    def focus_on_open(self, control) -> None:
        """Focus ``control`` every time the dialog opens.

        QDialog renders its content lazily on open, so the native
        ``autofocus`` attribute never fires for dynamically shown dialogs —
        the focus must be applied AFTER open() via ``run_method('focus')``
        (slightly delayed to get past the open animation).
        """
        self._focus_el = control

    def open(self) -> None:
        self._dialog.open()
        if self._focus_el is not None:
            el = self._focus_el
            ui.timer(0.05, lambda: el.run_method('focus'), once=True)

    def close(self) -> None:
        self._dialog.close()

    def on_show(self, handler) -> None:
        """Run ``handler`` every time the dialog is SHOWN. QDialog renders
        its content lazily on open and destroys it on close, so resetting
        field values must happen HERE — a set_value() while the dialog is
        closed can be lost when the content is re-created on open."""
        self._dialog.on('show', handler)
