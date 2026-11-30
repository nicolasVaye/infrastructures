"""CI guard: every audit action the backend can record must be translatable.

The audit trail renders ``t(f'audit.action.{action}')`` — when the key is
missing, ``t()`` falls back to the RAW KEY (the "audit.action.worker_login"
literal the users saw). Three layers must stay in sync with
``shared.enums.AuditAction``:

1. ``services/i18n.py`` — key ``audit.action.<value>`` present in ALL
   languages (``LANGUAGES``);
2. ``views/audit_content.py`` ``_AUDIT_THEMES`` — every action in EXACTLY ONE
   theme group (the module comment promises it; the filter UI relies on it);
3. every theme group key (``audit.group.*``) must itself be translated.

Adding an AuditAction member in shared/ without touching these fails here.
"""

from __future__ import annotations

from shared.enums import AuditAction
from services.i18n import LANGUAGES, _TRANSLATIONS
from views.audit_content import _AUDIT_THEMES


def _langs() -> list[str]:
    return list(LANGUAGES)


def test_every_audit_action_has_a_translation_in_all_languages() -> None:
    missing = []
    for action in AuditAction:
        key = f'audit.action.{action.value}'
        entry = _TRANSLATIONS.get(key)
        if entry is None:
            missing.append(f'{key} (clé absente)')
            continue
        for lang in _langs():
            if not entry.get(lang):
                missing.append(f'{key} [{lang}] vide')
    assert not missing, (
        'actions d’audit sans traduction (ajouter dans services/i18n.py) :\n  '
        + '\n  '.join(missing))


def test_every_audit_action_is_in_exactly_one_theme() -> None:
    seen: dict[str, int] = {}
    for _group_key, actions in _AUDIT_THEMES:
        for a in actions:
            seen[a] = seen.get(a, 0) + 1
    all_values = {a.value for a in AuditAction}
    not_covered = sorted(all_values - set(seen))
    duplicated = sorted(v for v, n in seen.items() if n > 1)
    unknown = sorted(set(seen) - all_values)
    assert not not_covered, (
        'AuditAction sans groupe dans _AUDIT_THEMES (views/audit_content.py) : '
        + ', '.join(not_covered))
    assert not duplicated, 'AuditAction dans plusieurs groupes : ' + ', '.join(duplicated)
    assert not unknown, 'groupes référençant des actions inconnues : ' + ', '.join(unknown)


def test_every_theme_group_key_is_translated() -> None:
    missing = []
    for group_key, _actions in _AUDIT_THEMES:
        entry = _TRANSLATIONS.get(group_key)
        if entry is None:
            missing.append(f'{group_key} (clé absente)')
            continue
        for lang in _langs():
            if not entry.get(lang):
                missing.append(f'{group_key} [{lang}] vide')
    assert not missing, (
        'groupes d’audit sans traduction (ajouter dans services/i18n.py) :\n  '
        + '\n  '.join(missing))
