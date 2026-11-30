# Upgrade NiceGUI — runbook & conventions (étape 3a)

Objectif : rendre la montée de version NiceGUI/Quasar (ex. vers 4.1.x) la plus
indolore possible en gelant le couplage actuel et en interdisant qu'il croisse.

## Le modèle en 3 couches (views → components → ui_kit → nicegui)

```
views/  ──►  components/  ──►  ui_kit  ──►  nicegui/ui
(pages)      (templates composés)   (primitives wrappés)   (seul contact NiceGUI)
```

- **`ui_kit`** : seul module autorisé à appeler `ui.<widget>` (wrappers
  passe-plats + `testid=`/`mark=`). Si NiceGUI 4 change une API, c'est le
  seul fichier à retoucher.
- **`components/`** : bibliothèque de templates composés, construits
  **uniquement** sur `ui_kit` (`dialogs.py`, `edit_dialog.py`,
  `notifications.py`, `buttons.py`, `pager.py`, `tree_table.py`, …).
  - `components/buttons.py` : `btn(text, variant='primary'|'secondary'|'outline'|'ghost'|'danger'|'success', size=..., testid=...)` — la charte des boutons en un seul endroit (classes `button button-*` de global-css.css + `no-caps`).
  - `components/notifications.py` : `notify_success/error/warning/info(...)` au-dessus de `notify(...)`.
  - `EditDialog.focus_on_open(control)` : focus automatique d'un champ à l'ouverture d'une popup (`run_method('focus')` après `open()` — l'attribut natif `autofocus` ne se déclenche pas dans un QDialog affiché dynamiquement).
- **`views/`** : pages uniquement — widgets via `components` ou `ui_kit`.
- Exceptions : conteneurs de layout purs (`ui.row/column/element/space/html/label/timer`) et annotations de type (`-> ui.button`) restent autorisés partout.

Règles appliquées par `test_ui_conventions.py` : aucun `ui.dialog(` brut hors
`components/` (toute popup est un template), aucun appel wrappé brut dans
`components/` (ils sont 100 % `ui_kit`), règle par fichier + ratchets pour le
reste de `views/`.

## Pourquoi

NiceGUI s'appuie sur Quasar. Ce projet touche aux classes internes de Quasar
à 4 endroits : `frontend/app/assets/css/global-css.css` (thème, ~170
sélecteurs `.q-*`), le JS inline des vues (`dcim_assets.py`, `main.py`...),
les balises de slots `<q-th>/<q-td>` des tables, et les sélecteurs `.q-*`
des tests e2e Playwright (~193). Une upgrade qui renomme des classes Quasar
casserait tout ça d'un coup.

## Les conventions (appliquées par des tests)

| Règle | Où | Comment |
|---|---|---|
| Tout élément UI neuf créé via la façade | `frontend/app/ui_kit.py` | `ui_kit.button('X', testid='nb-add', on_click=...)` — jamais `ui.button(...)` directement |
| Sélecteur e2e stable = `data-testid` | `scripts/e2e/_e2e.py` | `page.locator(tid('nb-add'))` → `[data-testid="nb-add"]` — jamais `.q-btn` & co |
| Marker pour la simulation NiceGUI | `ui_kit` | `ui_kit.button(..., mark='probe')` → `user.find(marker='probe')` |
| Pas de sélecteur `.q-*` dans le code neuf | app + e2e | cible `[data-testid=...]` à la place |
| Éléments non wrappés | `ui_kit.tag(el, testid=...)` | pour `ui.html`, `ui.label`, etc. |

`ui_kit` est une façade de **purs passe-plats** (aucun comportement ajouté) :
si NiceGUI 4 change un rendu, c'est le seul module à adapter.
Éléments wrappés (`ui_kit.WRAPPED`) : badge, button, card, checkbox, dialog,
icon, input, menu, select, switch, tab, table, tabs, tooltip.
Les balises de slots Quasar (`<q-th>`, `<q-td>`) et les classes utilitaires
(`q-ml-xs`) restent acceptées : ce sont l'API de slot de `ui.table`, pas des
sélecteurs.

## Le garde-fou : tests de conformité

`frontend/app/tests/test_ui_conventions.py` (step CI dédié `ui-conventions`
dans le job `quality` GitHub + Gitea, et étape dédiée dans `make check`)
combine deux mécanismes :

1. **Règle par fichier** — **migration terminée** : `LEGACY_RAW_CALL_FILES`
   est vide et `MAX_RAW_UI_CALLS = 0` → tout fichier de `frontend/app` doit
   créer ses widgets via `ui_kit` (un seul appel brut `ui.<widget>(` échoue).
   Règles dédiées : aucun `ui.dialog(` hors `components/`, et `components/`
   100 % `ui_kit`. Les `.q-*` restent ratchetés via `LEGACY_APP_Q_FILES` /
   `LEGACY_E2E_Q_FILES` + `MAX_APP_Q_SELECTORS` / `MAX_E2E_Q_SELECTORS` /
   `MAX_CSS_Q_SELECTORS` (travail restant : remplacer les sélecteurs JS/e2e
   legacy par des `data-testid`).
2. **Ratchet global** — les constantes `MAX_*` ne peuvent que diminuer.

Historique : `views/dcim/devices_netbox.py` a été le pilote (ui_kit + 22
`data-testid`), puis migration mécanique de toutes les vues + `header.py`
(347 appels) + `components/` (22 appels) en une vague, validée par
`make check` + la suite e2e.

## Runbook de l'upgrade elle-même (étape 3b, à faire le jour J)

1. Lire les release notes NiceGUI 4.x (breaking changes) + Quasar changelog.
2. `uv lock --upgrade` ciblé dans `frontend/` uniquement ; garder les autres
   packages (backend/worker) sur leurs versions validées.
3. `make check` (compile + i18n + ruff + 3 suites pytest, dont les ratchets).
4. Stack docker rebuild ; `make test-e2e` (les scénarios encore en `.q-*`
   sont les premiers à lâcher — les migrer au fil de l'eau via le workflow
   ci-dessus).
5. Points de vigilance connus : `global-css.css` (thème sombre, `.q-table`),
   le JS du drawer dans `app/main.py` (`.q-drawer--left`,
   `.q-page-container`), les slots `<q-th>/<q-td>` des tables, le plugin de
   test `nicegui.testing` (fixtures `user`/`screen`).
