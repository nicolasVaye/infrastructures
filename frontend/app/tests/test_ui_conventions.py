"""Conformance tests for the ui_kit / data-testid conventions.

Goal (see ``upgrade-nicegui.md`` at the repo root): keep the NiceGUI/Quasar
coupling from GROWING so that a future NiceGUI 4 upgrade has as few touch
points as possible. Two mechanisms:

1. PER-FILE rule — any file NOT in the LEGACY_* lists must be "clean":
   - app code: no raw ``ui.<wrapped element>(...)`` call (use ``ui_kit``),
     no ``.q-*`` CSS selector (JS inline included);
   - e2e scripts: no ``.q-*`` selector (use ``tid('...')`` = data-testid).
2. RATCHET — the TOTAL counts may only go DOWN. When you migrate a file to
   the conventions: remove it from the LEGACY_* list AND lower the
   corresponding MAX_* constant by the number of occurrences you removed.

If one of these tests fails, the message tells you which file/line is
offending and how to fix it.
"""

from __future__ import annotations

import re
from pathlib import Path

FRONTEND_DIR = Path(__file__).resolve().parents[2]  # frontend/
REPO_DIR = FRONTEND_DIR.parent
APP_DIR = FRONTEND_DIR / 'app'
E2E_DIR = REPO_DIR / 'scripts' / 'e2e'
GLOBAL_CSS = APP_DIR / 'assets' / 'css' / 'global-css.css'

# Elements wrapped by ui_kit (frontend/app/ui_kit.py) — keep in sync with
# ui_kit.WRAPPED (test_ui_kit_wraps_all_coupled_elements enforces it).
WRAPPED_ELEMENTS = (
    'badge', 'button', 'card', 'checkbox', 'dialog', 'icon', 'input',
    'menu', 'select', 'switch', 'tab', 'table', 'tabs', 'tooltip',
)
_RAW_UI_CALL = re.compile(r'\bui\.(?:' + '|'.join(WRAPPED_ELEMENTS) + r')\(')
_Q_SELECTOR = re.compile(r'\.q-[a-z][a-z0-9-]*')

# ── RATCHETS (do NOT raise — lower them when migrating a file) ──────────────
MAX_RAW_UI_CALLS = 385      # raw ui.<wrapped>( calls left in frontend/app
MAX_APP_Q_SELECTORS = 37    # .q-* selectors in frontend/app/**/*.py
MAX_E2E_Q_SELECTORS = 193   # .q-* selectors in scripts/e2e/*.py
MAX_CSS_Q_SELECTORS = 170   # .q-* selectors in global-css.css

# Files that may still violate the per-file rules until they are migrated.
# Paths relative to frontend/ (app code) or basenames (e2e).
_EXCLUDED_APP_FILES = {'app/ui_kit.py', 'app/tests/test_ui_conventions.py'}
LEGACY_RAW_CALL_FILES = frozenset({
    "app/components/dialogs.py",
    "app/components/dropzone.py",
    "app/components/edit_dialog.py",
    "app/components/pager.py",
    "app/components/password_form.py",
    "app/components/sidebar_hint.py",
    "app/components/tree_table.py",
    "app/header.py",
    "app/views/audit_content.py",
    "app/views/change_password_content.py",
    "app/views/_common.py",
    "app/views/dashboard_content.py",
    "app/views/dcim/common.py",
    "app/views/dcim_content.py",
    "app/views/dcim/devices.py",
    "app/views/dcim/models.py",
    "app/views/dcim/plan.py",
    "app/views/dcim/rack_view.py",
    "app/views/dcim/sites.py",
    "app/views/dcim/stock_cards.py",
    "app/views/design_system_content.py",
    "app/views/examples_content.py",
    "app/views/icons_content.py",
    "app/views/idps_content.py",
    "app/views/jobs_content.py",
    "app/views/job_secrets_content.py",
    "app/views/job_sources_content.py",
    "app/views/login_content.py",
    "app/views/oidc_callback_content.py",
    "app/views/orders_content.py",
    "app/views/packings_content.py",
    "app/views/pallets_content.py",
    "app/views/passwords_content.py",
    "app/views/print_demo_content.py",
    "app/views/production_content.py",
    "app/views/sessions_content.py",
    "app/views/settings_content.py",
    "app/views/shipping_content.py",
    "app/views/users_content.py",
    "app/views/user_settings_content.py",
    "app/views/workers_content.py",
})
LEGACY_APP_Q_FILES = frozenset({
    "app/components/tree_table.py",
    "app/main.py",
    "app/views/dcim/stock_cards.py",
    "app/views/dcim_assets.py",
})
LEGACY_E2E_Q_FILES = frozenset({
    "_e2e.py",
    "test_2fa.py",
    "test_buttons.py",
    "test_dcim_view_persist.py",
    "test_dialog_required.py",
    "test_map_click_live.py",
    "test_map_move_undo.py",
    "test_map_nofly.py",
    "test_map_search.py",
    "test_map_selection_style.py",
    "test_middle_mode_memory.py",
    "test_passwords.py",
    "test_plan_pan.py",
    "test_rack_autoplace.py",
    "test_rack_delete_blocked.py",
    "test_rack_delete_undo.py",
    "test_rack_equip_width.py",
    "test_racks_undo.py",
    "test_rack_view_catalog.py",
    "test_responsive_prefs.py",
    "test_roles_i18n.py",
    "test_room_address_mismatch.py",
    "test_room_dialog_loading.py",
    "test_room_dims_required.py",
    "test_room_kind_map_icon.py",
    "test_room_protection_panel.py",
    "test_sidebar.py",
    "test_sites_plan_mode.py",
    "test_sites_tree_colwidth.py",
    "test_splitters.py",
    "test_stocks.py",
    "test_stock_view.py",
    "test_tree_clicks.py",
    "test_tree_no_hscroll.py",
    "test_undo_edit_persist.py",
})


def _app_py_files() -> list[tuple[str, str]]:
    """(relative posix path, content) for every app .py file scanned."""
    out = []
    for f in sorted(APP_DIR.rglob('*.py')):
        rel = f.relative_to(FRONTEND_DIR).as_posix()
        if '.venv' in f.parts or rel in _EXCLUDED_APP_FILES:
            continue
        out.append((rel, f.read_text(encoding='utf-8')))
    return out


def _e2e_files() -> list[tuple[str, str]]:
    return [(f.name, f.read_text(encoding='utf-8'))
            for f in sorted(E2E_DIR.glob('*.py'))]


def _offenders(pattern: re.Pattern[str], files: list[tuple[str, str]],
               legacy: frozenset[str]) -> list[str]:
    """Files NOT in the legacy list whose content matches the pattern."""
    bad = []
    for name, content in files:
        if name in legacy:
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if pattern.search(line):
                bad.append(f'{name}:{lineno}: {line.strip()[:100]}')
                break
    return bad


# ── ui_kit façade ────────────────────────────────────────────────────────────

def test_ui_kit_wraps_all_coupled_elements() -> None:
    import ui_kit
    assert set(ui_kit.WRAPPED) == set(WRAPPED_ELEMENTS), (
        'ui_kit.WRAPPED and WRAPPED_ELEMENTS (this file) must stay in sync')
    for name in WRAPPED_ELEMENTS:
        assert callable(getattr(ui_kit, name)), f'ui_kit.{name} missing'
    # the facade itself must not instantiate wrapped elements directly
    src = (APP_DIR / 'ui_kit.py').read_text(encoding='utf-8')
    assert not _RAW_UI_CALL.search(src), 'ui_kit.py must use getattr(ui, ...) only'


def test_ui_kit_wrappers_pose_testid_and_mark() -> None:
    """Runtime check: the wrappers really set data-testid + the NiceGUI
    marker on the created element (elements are created on the auto-index
    page — no running app needed)."""
    from nicegui import ui
    import ui_kit

    btn = ui_kit.button('ProbeBtn', testid='probe-btn', mark='probe-mark')
    assert isinstance(btn, ui.button)
    assert btn.props.get('data-testid') == 'probe-btn'
    assert 'probe-mark' in btn._markers

    tbl = ui_kit.table(columns=[], rows=[], row_key='id', testid='probe-tbl')
    assert isinstance(tbl, ui.table)
    assert tbl.props.get('data-testid') == 'probe-tbl'

    # tag() covers the non-wrapped elements (ui.label, ui.html, ...)
    lbl = ui_kit.tag(ui.label('x'), testid='probe-lbl')
    assert lbl.props.get('data-testid') == 'probe-lbl'

    # no testid -> no attribute (pure pass-through, rendering unchanged)
    plain = ui_kit.button('Plain')
    assert 'data-testid' not in plain.props


# ── app code: raw ui.* calls ─────────────────────────────────────────────────

def test_new_app_files_use_ui_kit() -> None:
    bad = _offenders(_RAW_UI_CALL, _app_py_files(), LEGACY_RAW_CALL_FILES)
    assert not bad, (
        'raw ui.<element>(...) calls are only allowed in LEGACY_RAW_CALL_FILES '
        '— use ui_kit.<element>(..., testid=...) instead:\n  '
        + '\n  '.join(bad))


def test_raw_ui_call_ratchet() -> None:
    total = sum(len(_RAW_UI_CALL.findall(content))
                for _, content in _app_py_files())
    assert total <= MAX_RAW_UI_CALLS, (
        f'{total} raw ui.* calls in frontend/app > ratchet {MAX_RAW_UI_CALLS}. '
        'Do not add new ones: use ui_kit. If you migrated a file, lower '
        'MAX_RAW_UI_CALLS by the occurrences you removed and drop the file '
        'from LEGACY_RAW_CALL_FILES.')


# ── app code: .q-* selectors (JS inline included) ────────────────────────────

def test_new_app_files_have_no_quasar_selectors() -> None:
    bad = _offenders(_Q_SELECTOR, _app_py_files(), LEGACY_APP_Q_FILES)
    assert not bad, (
        '.q-* CSS selectors are only allowed in LEGACY_APP_Q_FILES — in new '
        'code target [data-testid=...] (ui_kit testid=) instead:\n  '
        + '\n  '.join(bad))


def test_app_quasar_selector_ratchet() -> None:
    total = sum(len(_Q_SELECTOR.findall(content))
                for _, content in _app_py_files())
    assert total <= MAX_APP_Q_SELECTORS, (
        f'{total} .q-* selectors in frontend/app > ratchet {MAX_APP_Q_SELECTORS}. '
        'Migrate the offending JS to [data-testid=...] and lower the ratchet.')


# ── e2e scripts: .q-* selectors ──────────────────────────────────────────────

def test_new_e2e_files_use_data_testid() -> None:
    bad = _offenders(_Q_SELECTOR, _e2e_files(), LEGACY_E2E_Q_FILES)
    assert not bad, (
        '.q-* selectors are only allowed in LEGACY_E2E_Q_FILES — new e2e '
        "code uses tid('name') = [data-testid=...] (see _e2e.py):\n  "
        + '\n  '.join(bad))


def test_e2e_quasar_selector_ratchet() -> None:
    total = sum(len(_Q_SELECTOR.findall(content))
                for _, content in _e2e_files())
    assert total <= MAX_E2E_Q_SELECTORS, (
        f'{total} .q-* selectors in scripts/e2e > ratchet {MAX_E2E_Q_SELECTORS}. '
        'Migrate scenarios to tid()/data-testid and lower the ratchet.')


# ── global CSS ───────────────────────────────────────────────────────────────

def test_global_css_quasar_ratchet() -> None:
    total = len(_Q_SELECTOR.findall(GLOBAL_CSS.read_text(encoding='utf-8')))
    assert total <= MAX_CSS_Q_SELECTORS, (
        f'{total} .q-* selectors in global-css.css > ratchet '
        f'{MAX_CSS_Q_SELECTORS}. Prefer CSS variables / ui_kit-level classes; '
        'if a rule is unavoidable, discuss it and lower the ratchet only '
        'downward as rules get removed.')
