# Design du frontend (NiceGUI)

> Document de référence — à maintenir à chaque évolution structurante.
> Dernière mise à jour : v7.97 (découpage DCIM + treeviews unifiés).

## 1. Vue d'ensemble

Le frontend est une application **NiceGUI 3.18** (Python, pas React) : le
rendu est piloté côté serveur, le navigateur ne fait tourner ni logique
métier ni état applicatif. C'est un **client REST pur** du backend — il ne
touche jamais la base de données directement.

```
Navigateur ── websocket (éléments/évènements) ──► NiceGUI (uvicorn :8080)
   │                                                │
   └── PWA (sw.js, cache CSS/JS versionné)           └── httpx (client sync,
                                                        Bearer JWT) ──► backend :8000
```

## 2. Structure du code

```
frontend/app/
├── main.py                 pages, routes, layout de base, cycle de vie
├── header.py               header + nav-bar (arborescence, hub sticky)
├── core/                   security (session locale), database (ApiSession),
│                           backend_assets (proxy+cache), logging_config
├── services/               i18n (dictionnaire en/de/fr), api_client (heartbeat),
│                           events_client (SSE), theme, tz, user_service…
├── components/             EditDialog (template de dialog), tree_table,
│                           elevation (jauge 2FA), notifications, dialogs…
└── views/                  une vue par page ; package dcim/ pour le hub DCIM
```

### Le hub DCIM (v7.97)

`views/dcim_content.py` est l'**orchestrateur** (401 lignes) : état de la
page (`state`), caches de listes (`cache`), registre de refreshers, ancre
stable des dialogs, KPIs, vue d'ensemble, et le dispatch vers les
sections. Chaque section vit dans son module (`views/dcim/sites.py`,
`racks.py`, `devices.py`, `models.py`, `rack_view.py`) avec **injection de
dépendances par paramètres** (les variables libres identifiées par
`symtable` deviennent les paramètres de la fonction — corps inchangés).
Les helpers partagés (client REST, badges, cellules owner) sont dans
`views/dcim/common.py`, les assets statiques (JS carte/plan, slots,
icônes SVG, géocodage) dans `views/dcim_assets.py`.

## 3. Modèle de navigation (SPA)

- **Une seule `@ui.page('/')`** avec `ui.sub_pages` : tout le site est un
  même chargement navigateur (mode SPA). Le layout (header, nav, drawer)
  est construit **une fois** ; naviguer = reconstruire le contenu de la
  sous-page.
- La nav-bar (`header.py`) : liens simples + **branches dépliables**
  (`add_nav_branch`) pour Datacenters (overview + 4 sections) ; hub
  « App Settings » épinglé en bas ; sélection re-déplie la branche parente.
- La propagation d'identité entre onglets passe par un **watcher
  d'empreinte** (storage par navigateur + timer) qui recharge la page si
  l'identité a changé sous ses pieds.

## 4. État et stockages

| Stockage | Portée | Contenu |
|---|---|---|
| `app.storage.user` | par cookie de navigateur | tokens JWT, rôle, préférences (langue, thème, largeurs), compteurs SSE |
| `app.storage.client` | par onglet (client NiceGUI) | ancre de dialogs, timers debug, empreinte d'identité |
| `state` (dict du build) | par build de page | sélection, filtres, zoom plan, piles d'undo |
| `cache` (dict du build) | par build de page | listes DCIM pour les dialogs |

Règle critique : **jamais `app.storage` depuis une tâche de fond** —
toujours une queue + `ui.timer` (pattern `_drain`).

## 5. Temps réel (SSE)

Chaîne : mutation backend → `pg_notify` → backend LISTEN → fanout (seq +
ring buffer 200) → `GET /events` (keepalive 15 s) → `events_client`
(watchdog 25 s, replay `Last-Event-ID`, `_resync` si trou) → queue locale
→ `ui.timer(0.5)` → **bump de compteurs** dans `app.storage.user`
(`dcim_refresh_counter`, `users_refresh_counter`…).

Les rafraîchissements SSE sont des **signaux, pas des données** : le timer
d'un onglet voit le compteur bouger, REFETCH en REST et re-rend par
**diff de signatures** (rebuild zéro si rien ne change). Les timers sont
déclarés via `debug_timer` (visibles dans le bandeau `UI_DEBUG=1`, la
plupre page-scoped pour mourir avec la page).

## 6. Système de design UI

- CSS maison (`assets/css/global-css.css`), pas de Tailwind : classes
  `card`, `badge badge-*`, `button button-primary|secondary|ghost`,
  `field-label`, `text-muted` ; variables CSS (thème clair/sombre).
- **Toute popup d'édition passe par `EditDialog`** (libellé au-dessus du
  champ, footer Annuler/Enregistrer en bas à droite, bouton grisé tant
  que rien n'a changé via `track()`, builders `text/number/select`).
- Les dialogs créés depuis un contexte refreshable vivent dans une
  **ancre stable** (`storage.client['dialog_anchor']`) — sinon le canary
  NiceGUI les supprime au premier refresh.
- Boutons : `.props('no-caps')` sans `flat` (noir sur noir sinon).
- Les tables émulant un arbre passent par **`components/tree_table.py`**
  (conventions de rows : `indent`, `flag`, `icon_html`/`picto`+`dot`,
  `chevron: 'before'|'after'|''`, `tip` = tooltip de ligne optionnel),
  flags cachés consommés par le CSS
  `tr:has(td .flag)`. **Le template ne porte AUCUN @click sur les divs de
  ligne** (un `.stop` conditionnel de Vue s'exécute inconditionnellement
  et tuait les `rowClick`, v7.99) : la sélection ET le pliage au clic de
  ligne vivent dans le handler `rowClick` de la page.

## 7. i18n

Dictionnaire `_TRANSLATIONS` dans `services/i18n.py` (835 clés), une clé =
trois langues obligatoires (en/de/fr), vérifié par `scripts/check_i18n.py`
(gate CI). Liaison dynamique par `i18n.bind()` pour les libellés construits
une fois (header/nav).

## 8. Client API & authentification

`core/database.get_session()` fournit une session httpx sync portant les
JWT du storage (refresh automatique) ; `api_client.heartbeat` (15 s)
maintient la session backend vivante et réagit aux révocations. Le login
stocke les tokens ; le middleware interne gère la redirection `/login` ;
la **2FA admin** gâte les écritures via la **jauge d'élévation**
(`components/elevation.py`, 10 s de poll in-place, dialog de code ouvert
automatiquement sur un 403 « Elevation required »).

## 9. PWA

Service worker `assets/pwa/sw.js` : cache CSS/JS versionné
(`nicestack-v<version>`), `reg.update()` au chargement pour reprendre le
nouveau cache dès le premier reload. **Bumper la version à chaque
changement de CSS statique** (règle choré).

## 10. Ce qui dérive volontairement des usages SPA classiques

- Rien ne vit côté client : pas de state JS, pas de store — l'unique source
  de vérité est le couple serveur + REST. Le JS injecté est ponctuel et
  documenté (splitter sidebar, drag du plan, tuiles carte).
- Le re-rendu par **signatures** (et non par diff générique) demande
  d'inclure TOUT ce qui est visible dans la signature — piège documenté
  dans AGENTS (le point vert des baies, v7.92).
