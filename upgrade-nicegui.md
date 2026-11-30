# Upgrade NiceGUI — runbook & conventions (étape 3a)

Objectif : rendre la montée de version NiceGUI/Quasar (ex. vers 4.1.x) la plus
indolore possible en gelant le couplage actuel et en interdisant qu'il croisse.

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

`frontend/app/tests/test_ui_conventions.py` (tourne dans `make check` et la
CI, job frontend) combine deux mécanismes :

1. **Règle par fichier** — tout fichier PAS dans une liste `LEGACY_*` doit
   être conforme (les fichiers historiques y sont, en attendant d'être
   migrés).
2. **Ratchet global** — les constantes `MAX_*` (appels `ui.*` bruts,
   sélecteurs `.q-*` dans app/e2e/CSS) ne peuvent que diminuer.

### Workflow de migration d'un fichier (ex. `views/dcim/devices.py`)

1. Remplacer `ui.button(` → `ui_kit.button(` + `testid=` sur les éléments
   ciblés par des e2e ; remplacer les sélecteurs JS `.q-*` par
   `[data-testid=...]`.
2. Dans `test_ui_conventions.py` : retirer le fichier de `LEGACY_RAW_CALL_FILES`
   / `LEGACY_APP_Q_FILES` / `LEGACY_E2E_Q_FILES` et baisser le `MAX_*`
   correspondant du nombre d'occurrences supprimées.
3. `make check` + e2e des pages concernées (`make test-e2e` ou scénario ciblé).

Preuve que le pattern marche : `frontend/app/views/dcim/devices_netbox.py`
est 100 % migré (ui_kit + 22 `data-testid` : `nb-table`, `nb-search`,
`nb-filter-*`, `nb-apply`, `nb-prev/next`, `nb-export`, `nb-add`...).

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
