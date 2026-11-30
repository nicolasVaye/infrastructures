"""ui_kit — façade unique de création des éléments NiceGUI "couplants".

Pourquoi (voir ``upgrade-nicegui.md`` à la racine du dépôt) : NiceGUI s'appuie
sur Quasar, et ce projet touche aux classes internes ``.q-*`` (CSS global,
JS inline, sélecteurs e2e). Pour qu'une montée de version de NiceGUI/Quasar
n'ait qu'un seul point d'impact, tout le code UI neuf passe par cette façade.

Conventions (appliquées par ``app/tests/test_ui_conventions.py``) :

1. Code neuf / modifié : créer les éléments via ``ui_kit.<element>(...)``,
   jamais via ``ui.<element>(...)`` directement (liste ``WRAPPED`` ci-dessous).
   Les fichiers historiques non migrés sont dans ``LEGACY_RAW_CALL_FILES``
   (test de conformité) — un ratchet global interdit toute augmentation.
2. ``testid='...'`` : pose ``data-testid`` sur l'élément → sélecteur STABLE
   pour les e2e Playwright : ``[data-testid="..."]`` (helper ``tid()`` dans
   ``scripts/e2e/_e2e.py``). Ne JAMAIS sélectionner sur une classe ``.q-*``
   dans un test neuf (ratchet ``MAX_E2E_Q_SELECTORS``).
3. ``mark='...'`` : pose le marker NiceGUI (``el.mark()``) pour la simulation
   utilisateur (``user.find(marker=...)`` / ``user.should_see(marker=...)``).
4. Sélecteurs ``.q-*`` interdits dans le code neuf (JS inline compris) ;
   le CSS global est ratcheté (``MAX_CSS_Q_SELECTORS``). Les balises de slots
   Quasar (``<q-th>``, ``<q-td>``...) et les classes utilitaires (``q-ml-xs``)
   dans les templates de slots restent acceptées : elles font partie de l'API
   de slot de ``ui.table``, pas de nos sélecteurs.

Les wrappers sont de PURS passe-plats (aucun comportement ajouté) : si NiceGUI
4 change un rendu, seul ce module est à adapter. Pour les éléments non
wrappés (``ui.html``, ``ui.timer``, conteneurs de page...), utiliser
``ui_kit.tag(el, testid=...)``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from nicegui import ui

T = TypeVar('T', bound=ui.element)

#: Éléments wrappés par cette façade (les plus couplés à Quasar : boutons,
#: icônes, tables, dialogues, menus...). ``ui.label``/``ui.html``/conteneurs
#: de page ne sont PAS wrappés : aucun couplage ``.q-*`` à protéger.
WRAPPED = (
    'badge', 'button', 'card', 'checkbox', 'dialog', 'icon', 'input',
    'menu', 'select', 'switch', 'tab', 'table', 'tabs', 'tooltip',
)


def tag(el: T, testid: str | None = None, mark: str | None = None) -> T:
    """Pose ``data-testid`` / marker sur un élément quelconque (même non
    wrappé) et le retourne — pour les rares ``ui.html`` & co. inevitables."""
    if testid:
        el.props(f'data-testid={testid}')
    if mark:
        el.mark(mark)
    return el


def _wrap(name: str) -> Callable[..., Any]:
    factory = getattr(ui, name)

    def wrapper(*args: Any, testid: str | None = None, mark: str | None = None,
                **kwargs: Any) -> Any:
        return tag(factory(*args, **kwargs), testid, mark)

    wrapper.__name__ = name
    wrapper.__qualname__ = f'ui_kit.{name}'
    wrapper.__doc__ = f'Passe-plat vers ui.{name} + testid/mark — voir le docstring de ui_kit.'
    return wrapper


badge = _wrap('badge')
button = _wrap('button')
card = _wrap('card')
checkbox = _wrap('checkbox')
dialog = _wrap('dialog')
icon = _wrap('icon')
input = _wrap('input')
menu = _wrap('menu')
select = _wrap('select')
switch = _wrap('switch')
tab = _wrap('tab')
table = _wrap('table')
tabs = _wrap('tabs')
tooltip = _wrap('tooltip')

__all__ = ['WRAPPED', 'tag', *WRAPPED]
