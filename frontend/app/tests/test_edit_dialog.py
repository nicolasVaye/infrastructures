"""CI guard for the EditDialog.number placeholder crash.

Bug: a table row carrying the display placeholder '—' in a numeric field
(e.g. job_secrets tenant_id) was passed straight to ``ui.number(value='—')``,
which raises ``ValueError: invalid literal for int() with base 10: '—'`` and
kills the event handler (the edit dialog never opened, only a traceback in
the frontend log). EditDialog.number now coerces non-numeric values to None.
"""

from __future__ import annotations

from components.edit_dialog import EditDialog


def test_number_coerces_display_placeholder_to_none() -> None:
    dlg = EditDialog('probe')
    assert dlg.number('tenant', value='—').value is None
    assert dlg.number('empty', value='').value is None
    assert dlg.number('text', value='n/a').value is None


def test_number_keeps_real_numbers() -> None:
    dlg = EditDialog('probe')
    assert dlg.number('int', value=5).value == 5
    assert dlg.number('float', value=2.5).value == 2.5
    assert dlg.number('numeric string', value='7').value == 7
    assert dlg.number('none', value=None).value is None
