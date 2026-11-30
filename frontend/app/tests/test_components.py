"""Tests for the components/ layer (3-layer model: views -> components ->
ui_kit -> nicegui): the semantic factories must apply the charter classes /
props, and EditDialog.focus_on_open must register the control to focus.

Conformance (components must not use raw ui.*) is enforced separately by
test_ui_conventions.py::test_components_must_use_ui_kit.
"""

from __future__ import annotations

import pytest

from components import notifications
from components.buttons import VARIANTS, btn
from components.edit_dialog import EditDialog


# ── buttons.btn ──────────────────────────────────────────────────────────────

def test_btn_variants_apply_charter_classes() -> None:
    for variant, cls in VARIANTS.items():
        b = btn('X', variant=variant)
        for c in cls.split():
            assert c in b.classes, f'{variant}: {c} missing in {list(b.classes)}'
        assert 'no-caps' in b.props


def test_btn_size_testid_and_passthrough() -> None:
    b = btn('Save', variant='danger', size='sm', testid='save-btn',
            on_click=lambda: None)
    assert 'button-sm' in b.classes
    assert 'button-danger' in b.classes
    assert b.props.get('data-testid') == 'save-btn'


def test_btn_flat_is_a_prop_not_a_ctor_kwarg() -> None:
    # regression: ui.button(flat=True) raises TypeError — flat must go
    # through .props('flat')
    b = btn('Cancel', variant='secondary', flat=True)
    assert 'flat' in b.props
    assert 'no-caps' in b.props
    assert 'button-secondary' in b.classes


def test_btn_rejects_unknown_variant() -> None:
    with pytest.raises(ValueError):
        btn('X', variant='rainbow')


# ── notifications semantic variants ──────────────────────────────────────────

def test_notify_variants_map_to_toast_types(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(notifications, 'notify',
                        lambda message, **kw: calls.append((message, kw)))
    notifications.notify_success('ok')
    notifications.notify_error('ko')
    notifications.notify_warning('careful')
    notifications.notify_info('fyi')
    assert calls == [
        ('ok', {'type': 'positive'}),
        ('ko', {'type': 'negative'}),
        ('careful', {'type': 'warning'}),
        ('fyi', {'type': 'info'}),
    ]


# ── EditDialog.focus_on_open ─────────────────────────────────────────────────

def test_focus_on_open_registers_control() -> None:
    dlg = EditDialog('probe')
    name = dlg.text('Name')
    pw = dlg.text('Password')
    assert dlg._focus_el is None
    dlg.focus_on_open(name)
    assert dlg._focus_el is name
    dlg.focus_on_open(pw)
    assert dlg._focus_el is pw
