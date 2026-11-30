"""Semantic button factory — the ONLY place the button charter classes live.

Variants map to the CSS classes of global-css.css (``button button-*``);
``no-caps`` is the project standard. Built on ``ui_kit.button`` so testid/
mark and any future NiceGUI adaptation stay centralized.

Usage:
    from components.buttons import btn
    btn('Save', variant='primary', on_click=save, testid='save-btn')
    btn('Cancel', variant='outline', flat=True, on_click=dlg.close)
"""

from __future__ import annotations

from typing import Any

import ui_kit

#: variant -> charter CSS classes (global-css.css ``.button-*``)
VARIANTS = {
    'primary': 'button button-primary',
    'secondary': 'button button-secondary',
    'outline': 'button button-outline',
    'ghost': 'button button-ghost',
    'danger': 'button button-danger',
    'success': 'button button-success',
}


def btn(text: str = '', *, variant: str = 'primary', icon: str | None = None,
        size: str | None = None, flat: bool = False, testid: str | None = None,
        mark: str | None = None, **kwargs: Any):
    """Charter button: ``variant`` picks the CSS class, ``size`` adds
    ``button-sm``/``button-lg``, ``flat=True`` applies the Quasar ``flat``
    prop (NOT a ui.button constructor kwarg — it would raise TypeError).
    Everything else passes through to ``ui_kit.button`` (``on_click=``,
    ``color=``, ...)."""
    if variant not in VARIANTS:
        raise ValueError(f'unknown button variant {variant!r} — one of {sorted(VARIANTS)}')
    cls = VARIANTS[variant] + (f' button-{size}' if size else '')
    props = 'no-caps' + (' flat' if flat else '')
    return ui_kit.button(text, icon=icon, testid=testid, mark=mark, **kwargs) \
        .props(props).classes(cls)
