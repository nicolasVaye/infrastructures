# AGENTS.md — Guide de contexte pour agent IA (VS Code / API Mistral)

Projet : **infrastructures** — application de gestion d'infrastructures.
Ce fichier transfère le contexte accumulé sur des dizaines d'itérations. **Lisez-le en entier avant de modifier quoi que ce soit.**

---

## 1. Stack & structure

```
infrastructures/
├── backend/            # FastAPI (app/main.py, api/, core/, events.py)
├── frontend/           # NiceGUI (app/main.py, views/, components/, services/)
├── shared/             # Code partagé (src/, client async httpx partagé)
├── docker-compose.yaml # backend + frontend + postgres (+ keycloak via profile)
└── Makefile            # make rebuild = rebuild complet des conteneurs
```

- **Backend** : FastAPI + SQLAlchemy async (asyncpg). Entrée `backend/app/main.py`, montée via `uvicorn app.main:app`. Seul middleware : `CORSMiddleware`.
- **Frontend** : NiceGUI (Python, pas React). Le frontend consomme l'API backend via httpx (token Bearer dans `app.storage.user['access_token']`).
- **DB** : PostgreSQL en prod (docker compose), fallback SQLite en dev. Notifications temps réel via `pg_notify` / `LISTEN`.

## 2. Mécanisme temps réel (SSE) — cœur du sujet

Chaîne complète : mutation → `notify_event()` (pg_notify DANS la transaction) → backend LISTEN (`backend/app/events.py`, canal `infra_events`) → `_fanout()` (seq monotonic + ring buffer 200 events) → SSE subscribers (asyncio.Queue par connexion) → `GET /events` (StreamingResponse, keepalive `: keepalive\n\n` toutes les 15 s) → client httpx côté NiceGUI (`frontend/app/services/events_client.py`) → queue locale → `ui.timer(0.5)` `_drain()` → `handle_event()` (page context).

Points clés :
- **Replay** : le client renvoie `Last-Event-ID` (dernier `id:` reçu) ; le backend rejoue depuis le ring buffer. Si trou > fenêtre : trame `_resync` → le client bump tous les compteurs de refresh.
- **Watchdog client** : `WATCHDOG = 25.0` — chaque chunk est attendu via `asyncio.wait_for(aiter.__anext__(), 25)`. Silence > 25 s ⇒ break ⇒ reconnexion ⇒ replay.
- **Auth** : le SSE exige un Bearer token. Un agent qui teste avec curl doit d'abord obtenir un token (login ou admin bootstrap).
- **Observabilité v7.45** :
  - Backend logs INFO : `SSE subscriber #N connected/disconnected`, `SSE event seq=N fanned out to M subscriber(s)`, `SSE keepalive #N sent`.
  - `GET /system/sse-stats` (admin) : `{subscribers, seq, buffered, keepalives, fanouts}`.
  - `GET /system/events-log` : table `event_log` (incidents SSE/LISTEN, drops, replay gaps).
  - Panneau UI : **App Settings → onglet General → carte "Realtime Diagnostics"** (badge statut SSE, âge des données, seq, chips backend vs client, journal scrollable).
  - Client stocke son état dans `app.storage.user['sse_status']` : `{connected, last_error, last_seq, last_chunk_ts, events, connects}`.

## 3. 🐛 BUG SSE (CAUSE TROUVÉE, FIX APPLIQUÉ après v7.45)

**Symptôme (v7.44/v7.45)** : le flux SSE s'ouvre, la première trame (`retry: 5000\n: connected`) arrive, puis plus rien : aucun keepalive, aucun événement, le read-timeout httpx 45 s ne se déclenche jamais (une seule connexion, aucun retry), panneau figé sur "connected, last data received Xs ago (seq 0)".

**Cause racine (prouvée dans la source NiceGUI 3.18.0, `client.py` `handle_disconnect`)** :
`install_event_listener()` enregistrait `app.on_disconnect(lambda: task.cancel())`
— un hook **global**. NiceGUI exécute TOUS les `app._disconnect_handlers` à la
déconnexion de **n'importe quel** client (autre onglet, autre navigateur, autre
utilisateur, ou drop websocket transient qui se reconnecte quelques secondes plus
tard pendant le délai de grâce de 20 s). Chaque disconnect étranger annulait donc
la tâche SSE de cet onglet : `CancelledError` → la tâche meurt en silence → état
gelé `connected: True` (le watchdog et le read-timeout ne peuvent plus tirer : la
tâche n'attend plus rien), `connects` reste à 1, aucune reconnexion. Le backend
était sain tout du long (keepalives continués, cf. compteurs v7.45).

**Fix** (`frontend/app/services/events_client.py`, `install_event_listener`) :
- hooks **par client** (`context.client.on_disconnect/on_connect`) au lieu du hook global ;
- les handlers agissent sur la tâche COURANTE lue dans `app.storage.client['events_task']` (jamais une référence capturée) ;
- `_rearm_stream` en `client.on_connect` redémarre la tâche si elle est morte : un drop transient qui se reconnecte (grâce NiceGUI) ne laisse plus l'onglet sans events, car le page builder ne se rejoue pas à la reconnexion et le garde `events_installed` empêchait toute réinstallation ;
- log INFO `Event stream task cancelled (last_seq=N)` sur annulation pour rendre le phénomène visible dans les logs.

**Vérification post-fix (docker compose)** : les compteurs `keepalives` de
`GET /system/sse-stats` et `connects`/`last_chunk_ts` du panneau Realtime
Diagnostics doivent avancer ensemble ; ouvrir/fermer un second onglet ne doit
plus figer le flux du premier ; un événement (login OIDC) doit arriver en seq > 0.

**Note résiduelle (corrigée)** : l'entrée `ui.run` active de `frontend/app/main.py`
est désormais la **variante 2 prod `reload=False`** (la variante dev est en
commentaire) — le conteneur frontend ne tourne plus avec l'auto-reloader.
Pour le dev local, re-basculer sur la variante 1.

## 4. Conventions du projet

- **Langue de code** : commentaires et docstrings en **anglais** ; UI trilingue **en/de/fr** via `frontend/app/services/i18n.py`, dict `_TRANSLATIONS`. Toute nouvelle clé doit exister dans les 3 langues, sans doublon (915 clés en v7.65). Vérification AST possible.
- **Tests/validations avant toute livraison** :
  ```bash
  python3 -m compileall -q backend/app frontend/app shared/src scripts
  python3 scripts/check_i18n.py    # clés en/de/fr complètes, zéro doublon
  ```
- **Timeouts/constants SSE** : `RECONNECT_DELAY=2.0`, `WATCHDOG=25.0` (client) ; keepalive 15 s, ring 200, queue maxsize 256 (backend). Ne pas modifier sans comprendre le replay.
- **Timezone** : timestamps stockés UTC, rendus via `frontend/app/services/tz.py` (`format_local()`), réglage admin clé `app_timezone` (table `app_settings`).
- **Style UI** : classes CSS custom (`card`, `badge badge-success|warning|danger|info|default`, `button button-primary|secondary|ghost`, `field-label`, `text-muted`), inline styles pour les dimensions. Pas de Tailwind.
- **NiceGUI** : les tâches de fond n'ont pas de contexte page → ne jamais toucher `app.storage` depuis une tâche ; passer par une queue + `ui.timer` (pattern `_drain()`). **Hooks de cycle de vie : TOUJOURS `context.client.on_connect/on_disconnect` (par client), jamais `app.on_disconnect` (global : se déclenche pour N'IMPORTE QUEL client qui se déconnecte et tuait la tâche SSE de chaque onglet — cause du bug SSE v7.44/45)**. **Refresh de tables : refreshable PAR CELLULE + signature par cellule (pattern `_users_tab` / `sessions_content`) — un refresh par ligne suffit à faire clignoter l'avatar à chaque heartbeat (last_activity bouge toutes les 15 s)**. **Ordre de rendu STABLE : `GET /sessions` est trié par `last_activity DESC` (brouillé par chaque heartbeat) — trier par une clé stable (`created_at`) sinon la table se rebuild entièrement à chaque poll.**
- **Onglets /settings LAZY (v7.48)** : NiceGUI exécute TOUS les blocs `ui.tab_panel` au rendu de la page — construire les 6 onglets d'un coup faisait payer ~10 appels REST + une sparkline par session AVANT le premier affichage. Pattern : un slot `ui.column` par panel, corps construit à la PREMIÈRE activation (`on_value_change` sur `ui.tabs` ; l'évènement initial arrive AVANT la création des slots → ignorer un slot manquant ; `ui.tab_panel` accepte le NOM en chaîne, l'objet `Tab` n'a plus d'attribut `.name`). Le logger `pages` loggue « Page 'X' built in N ms » pour chaque page (WARNING > 1,5 s) — c'est le meilleur proxy du ressenti d'affichage.
- **Perf / ressenti (outillage v7.48)** : `backend/tests/test_perf_volume.py` = sentinelles de latence sur une base seedée (450 users, 600 sessions, 3000 audit, 2500 activity) — budgets généreux, détecte les N+1 et les regressions de forme de requête (a attrapé `activity.py` : un `session.get` par utilisateur/sesion, corrigé en un seul `IN`). `make perf` = `scripts/perf_probe.py` (temps d'accès par URL authentifié, p50/p95, seuil `PERF_SLOW_MS`, exit 2 si dépassé). `make perf-ui` = `scripts/perf_ui.py` (Playwright : temps d'affichage réel des pages + première activation des onglets, budget `PERF_UI_SLOW_MS` ; cliquer les onglets PAR INDEX — les labels sont localisés et « Roles » matche « Users & roles » en sous-chaîne).
- **Pagination tableaux admin (v7.48)** : `components/pager.py` (composant partagé « Showing X–Y of Z » + chevrons, i18n `common.pager.*`). **Users/Sessions = pagination CLIENT** : toutes les données restent fetchées (badges online, sparklines bougent en live) ; seul le SLICE RENDU est paginé (50/page) — le rebuild par signature compare la slice visible, la page est reset sur filtre et clampée quand le total rétrécit. **Audit = pagination SERVEUR** (`GET /audit?limit&offset` + `/audit/count` avec le MÊME filtre `actions`, sinon total ≠ lignes paginées). Le pager ne rend jamais de boutons morts : une seule page → juste le compteur. Le journal du Realtime Diagnostics reste plafonné à 50 incidents (scroll area) : borné par design, pas de pagination.
- **Changement d'identité en cours de page (v7.48, bug 403 storm)** : `app.storage.user` est par NAVIGATEUR — se connecter en utilisateur de moindre privilège depuis le même navigateur (callback OIDC, login dans un autre onglet) échange les tokens SANS reconstruire la page ouverte. Une page /settings construite en admin continuait d'appeler les endpoints admin avec un token non-admin → tempête de « API error 403: Admin role required » ressentie comme « le SSE ne marche plus ». Fixes : (1) **watcher de rôle** dans `settings_content` (timer 5 s, `not _is_admin()` → redirection) ; (2) `_fetch` de users/sessions : ApiError 401/403 → arrêt silencieux ; (3) `audit_table` : 403 → carte muette. **Tout fetch d'un onglet admin doit gérer 401/403 silencieusement** — la page sera fermée par le watcher.
- **Tests SSE de propagation (v7.48)** : `backend/tests/test_sse_propagation.py` épingle le contrat évènements (login → `sessions_changed`, avatar → `user_updated` avec `user_id`, logout → `session_revoked` + `sessions_changed`, + lignes d'audit) via un abonné `events._subscribers` — **httpx ASGITransport ne peut PAS streamer GET /events** (il attend la fin de l'app ASGI) ; le transport SSE lui-même est couvert par `test_sse_events.py`. `make test-sse-ui` (scripts/sse_check.py, Playwright) = les scénarios d'acceptation en navigateur réel : login/avatar/logout visibles live depuis une page /settings ouverte (crée un user jetable « sse-check », le supprime en finally), + fermeture de la page admin quand l'identité quitte le navigateur (logout depuis un 2e onglet).
- **Propagation d'identité entre onglets (v7.48)** : `with_base_layout` (main.py) enregistre par client une empreinte `identity_seen = (user_id, role)` au build de la page et un timer 2 s qui recharge la page dès que le storage ne correspond plus. Cas couverts : login/logout dans un AUTRE onglet du même navigateur écrase `storage.user` (partagé par cookie) — sans ça le header/nav de l'onglet 1 restait figés sur l'ancienne identité (nom du dropdown, lien App Settings selon rôle) jusqu'à un F5 manuel que rien ne justifie pour l'utilisateur. **Point clé : un 2e login n'est possible que si la page /login des DEUX onglets a été ouverte AVANT le 1er login** (la vue login rebondit les navigateurs déjà authentifiés) — c'est le protocole de `make test-identity-ui` (scripts/identity_check.py, Playwright). Fingerprint = (user_id, role) uniquement : les changements d'avatar/nom passent déjà par `profile_version` (timer du header), pas de reload superflu.
- **Diagnostic identité/onglets (v7.48)** : chaque build de page loggue « Page 'X' built in N ms (session=<id-8-chars> user=<name>) » — le mapping onglet ↔ fichier storage ↔ identité est directement observable (`docker compose logs frontend | grep "Page '"`). Deux onglets avec des session ids différents = deux cookies distincts (course des premiers chargements en parallèle, partition Firefox ou conteneurs) = sessions indépendantes, F5 ne peut rien fusionner et le watcher d'identité n'a rien à détecter. Même id = session partagée, swap au 2e login → rechargement par le watcher. **Rappel : `.nicegui/` vit dans le conteneur frontend SANS volume — chaque rebuild efface les storages et déconnecte tous les navigateurs ; le comportement « partagé vs séparé » d'un utilisateur peut changer d'un run à l'autre pour cette seule raison.**
- **Identités par onglet / cookies partitionnés (v7.48)** : `app.storage.user` est clavé par le COOKIE de session, pas par onglet. En Chrome les onglets partagent le cookie → UNE identité par navigateur (le watcher de rôle couvre le swap). En Firefox (dFPI/cookie partitioning), le flux OIDC (redirection croisée Keycloak) peut donner à l'onglet un cookie PARTITIONNÉ → deux onglets = deux sessions indépendantes (admin + nico coexistent, logout de l'un n'affecte pas l'autre) — comportement observé et BÉNIN, pas un bug. Les fichiers `.nicegui/storage-user-<uuid>.json` (un par cookie) permettent de trancher en diagnostique. **Ne jamais assumer storage.user partagé ou isolé : les deux cas existent selon le navigateur ; tout code sensible au rôle doit réagir au changement (watcher) et tolérer 401/403 silencieusement.**
- **Bruit de logs Drawer (v7.48)** : le widget Drawer de NiceGUI interroge son état par JS attendu (1 s) à chaque connect ; si la page meurt à ce moment (F5, navigation logout) → ERROR traceback « JavaScript did not respond within 1.0 s ». Filtré par `_DrawerTeardownFilter` (core/logging_config.py) : uniquement les records 'nicegui' dont la traceback passe par `elements/drawer.py` — les vraies erreurs JS passent toujours.
- **Service worker / cache** : si un fichier CSS/JS précaché est modifié, bumper `CACHE` dans `frontend/app/assets/pwa/sw.js` (actuel : `nicestack-v7.65.0`) — le handler `activate` supprime tous les anciens caches. **Les entrées d'assets sont clavetées PAR PATHNAME** (`cache.match(url.pathname)` / `cache.put(url.pathname, …)`) : ne JAMAIS matcher avec `{ignoreSearch: true}` — la première version cachée d'un path gagnerait définitivement et le `?v=<mtime>` du `<link>` CSS serait vain. **Bug v7.65 (cause racine prouvée)** : avec `ignoreSearch`, le SW servait aux chargements NORMAUX la toute première version du CSS cachée ; Ctrl+Shift+R contourne le SW → CSS frais « corrige » ; logout/login repasse par le SW → vieux CSS de retour (Chrome ET Firefox). Diagnostic : en console, `caches.keys()` + `(await caches.open(k)).match('/assets/css/global-css.css')` et comparer au fetch réseau ; dernier recours `navigator.serviceWorker.getRegistration().then(r => r.unregister())` + `caches.keys().then(ks => ks.forEach(k => caches.delete(k)))`, puis reload.
- **Activité** : `POST /activity` attribue chaque navigation à la session JWT (`sid`, colonne `activity_events.session_id`). `GET /activity/users` = cumul PAR UTILISATEUR (Chrome+Firefox fusionnés, onglet Users) ; `GET /activity/sessions` = par SESSION (onglet Sessions, un graphe par navigateur). Sparkline partagée : `views/_common.activity_sparkline()`.
- **Logo / icônes** : les PNG statiques de `assets/icons` sont SUPPRIMÉS. Le backend génère toutes les icônes (ICO + PNG 192/512/maskable/apple-touch via Pillow) au `PUT /app/logo` et les sert par `GET /app/logo/icons/{name}` ; le frontend les expose en `/icon-*.png`, `/apple-touch-icon.png` avec fallback `logo.svg`. Le proxy frontend (`core/backend_assets.py`) cache 60 s (tue le spam 404 « pas de logo ») et est invalidé par la page settings après upload. Les SVG uploadés ne sont pas rasterisés (fallback SVG). **Propagation temps réel : `PUT/DELETE /app/logo` émet `app_settings_changed` (setting=logo, version) ; le frontend bump `logo_version` (le timer du header re-rend le logo en ≤2 s) et réécrit les `<link rel=icon>` avec `?v=` (les navigateurs ne rechargent JAMAIS un favicon spontanément, même avec no-cache).**
- **Splitter sidebar (v7.65)** : la poignée `.sidebar-collapse-handle` vit **DANS le drawer**, ancrée par CSS à son bord droit (`position:absolute; top:0; bottom:0; right:-8px; width:16px` — le drawer est le containing block, donc hors de la zone scrollante : elle ne défile pas avec les liens et n'est jamais cliquée par eux) : sa position est une CONSÉQUENCE du layout (drag, animation de toggle, restauration du modèle Quasar après un round-trip breakpoint) — **plus de `position:fixed` ni de synchro JS de `left`** (l'ancien modèle laissait la poignée détachée du bord à chaque phase manquée). Elle couvre **toute la hauteur** et est **transparente par défaut** (fond `var(--secondary)` + bordure uniquement au hover/active) pour ne pas mordre sur le pill de sélection du lien actif ; icône chevron 10 px avec `overflow:visible` (pointe jamais tronquée) ; masquée < 1024 px (`@media max-width: 1023.98px`). Le JS (`_SIDEBAR_SPLITTER_JS`, main.py) gère le drag (MINW 56, MAXW 400) et le **CLICK-toggle 56 ↔ 240** (seuil WIDE=180) : **ne jamais lire `getBoundingClientRect().width` comme largeur de départ d'un drag** (valeur transitoire en cours d'animation) — utiliser l'état `currentW` du script. **Le conteneur des pages (`.q-page-container`) porte un `padding-left` piloté par le MODÈLE Quasar : toute largeur de drawer appliquée en JS doit AUSSI mettre à jour ce padding** — `apply()` pour le drag, un follower rAF pendant l'animation du toggle. **v7.65 (bug « maximiser après avoir replié la nav-bar laisse un grand trou »)** : QLayout RÉ-ASSERT le `padding-left` du page-container depuis la largeur du MODÈLE Quasar à CHAQUE `resize` fenêtre (le drawer garde lui notre inline 56 → drawer 56 + padding 240) → le splitter JS **ré-assert `apply(currentW, false)` au `resize`** (rAF + setTimeout 150 ms, pour passer après le handler de QLayout) **UNIQUEMENT en mode standard** (`innerWidth >= BREAKPOINT=1024`, à garder synchronisé avec `breakpoint=1024` de header.py — en dessous, mode overlay/mobile, Quasar possède le layout). Le ResizeObserver du drawer ne doit **PAS adopter/persister** une largeur étrangère (il annulait le repli de l'utilisateur après un aller-retour sous le breakpoint) : il **ré-assert `currentW` sans persister**, seulement en mode standard et quand `currentW` est initialisé. `body.sidebar-wide` (≥180) pilote la visibilité des labels (`expanded`/`collapsed` ; en repli les icônes sont centrées). `overflow-x:hidden` + scrollbar slim (6 px webkit / `scrollbar-width:thin` + `scrollbar-color` Firefox) sur `.q-drawer--left .q-drawer__content` — sinon ascenseur horizontal/bottom parasite en largeur mini (Chrome). **PAS de `!important` sur la transition `.q-drawer`** : le script la désactive inline (`transition: none`) pendant le drag — avec `!important` le drawer continuait d'easer vers le curseur (décalage visible sur tout le drag). Largeur persistée par user : `POST /sidebar-width` (clamp serveur 56–400) ; le rendu serveur (header.py) clamp aussi la valeur lue. Test : `scripts/e2e/test_sidebar.py` (13 checks). **PIÈGE base dev** : les `ui_prefs` de l'admin en base de dev peuvent être polluées par les tests manuels (sidebar-width, dcim-plan-height…) → reset via `UPDATE users SET ui_prefs = jsonb_set(...) WHERE username='admin'`. **PIÈGE e2e** : un run interrompu laisse des fixtures `zz-*` → 409 en cascade ; purger (`DELETE FROM devices/racks/rooms/stocks/sites WHERE name LIKE 'zz-%'`).
- **Rafraîchissements SSE = signaux, pas des données** : un event SSE bump un compteur dans `app.storage.user` (`sessions_refresh_counter`, `users_refresh_counter`, `jobs_refresh_counter`…) ; un `ui.timer` de l'onglet voit le compteur bouger, REFETCH en REST et re-rend par diff de signatures. Un type de changement sans compteur écouté (ex: `user_updated` avant v7.46.3) n'est visible qu'au poll de 15 s — ajouter le compteur au handler ET l'écouter dans l'onglet.
- **Timeout d'inactivité du navigateur** : l'AuthMiddleware ne voit que les requêtes HTTP ; une SPA NiceGUI n'en émet plus après le chargement (tout passe par websocket). `last_activity` est donc rafraîchi par le **heartbeat** (`api_client.heartbeat`, timer 15 s en contexte page) — sans ça, 30 min d'usage SPA sans rechargement ⇒ le prochain F5 efface le storage et renvoie /login (symptôme vu « au hasard des navigateurs », pas lié au navigateur). Le backend, lui, considère une session connectée pendant 3 min après son dernier heartbeat (`heartbeat_ttl_seconds=180`). **Diagnostic « renvoyé sur /login »** : le middleware loggue chaque redirection (`Auth redirect: ... session_cookie=ABSENT/present`) — cookie ABSENT = politique/quirk du navigateur ; cookie present = le cookie a été REMPLACÉ par un id de session vide.
- **Rotation du cookie de session (bug Epiphany/WebKitGTK, v7.46.4)** : les sondes du navigateur (favicon, manifest, icônes, sw.js) partent SANS cookie dans WebKitGTK ; nos routes custom (`/logo`, `/favicon.ico`, `/manifest.json`, `/icon-*`, `/apple-touch-icon`, pas les statiques `/assets/`) mintent alors un id de session VIDE dont le Set-Cookie **écrase le vrai cookie** → le prochain F5 tombe sur /login bien que la session backend vive. Fix : `CookieRotationGuard` (frontend core/security.py), middleware OUTERMOST qui strip le Set-Cookie de ces routes — installé via `app.on_startup` avec le trick `app.middleware_stack = None` (Starlette refuse add_middleware après le premier lifespan). Ne pas ajouter de routes publiques custom sans les ajouter à `_COOKIE_SAFE_PATHS/PREFIXES`.
- **Sessions zombies** : un navigateur fermé sans logout laisse une session non révoquée jusqu'au job `maintenance.cleanup_sessions`. `GET /sessions?include_inactive=true` (admin) les retourne avec `active=false` ; l'onglet Sessions a un switch « sessions inactives » (rendu grisé + badge Offline) et une recherche par nom d'utilisateur (les chips par utilisateur ne s'affichent que si ≤ 8 utilisateurs — au-delà, seule la recherche est scalable).
- **Sécurité (v7.47)** : anti brute-force sur `POST /auth/login` (10 échecs/15 min par IP OU username, comptés dans l'audit `login_failed` → multi-répliques ; **le commit des `login_failed` AVANT le raise est vital** — la dépendance DbSession rollback sur HTTPException, sans commit explicite l'échec disparaissait de l'audit ET du compteur). Refresh tokens **tournants** : hash du dernier refresh stocké sur `sessions.refresh_token_hash` ; un rejeu révoque toute la session (audit `refresh_reused`). Mots de passe initiaux/reset **aléatoires par compte** (`generate_initial_password`, plus de constante partagée) : la réponse de `POST /users` et `/users/{id}/reset-password` porte le mot de passe à afficher une fois. **Toute écriture de mot de passe doit committer avant de retourner** (le teardown de la dépendance commit après l'envoi de la réponse : un client qui se logue immédiatement perd la course — bug réel observé). `validate_runtime_secrets()` (bootstrap) refuse les JWT_SECRET faibles (< 32, défauts connus) sauf `INSECURE_DEV=1` (fixtures de test). Port API publié sur `127.0.0.1` uniquement. CSP : pas de header (NiceGUI ne supporte pas les nonces — voir README §Sécurité) ; TLS inter-services à faire au scale-out. Scale frontend > 1 réplique : `NICEGUI_REDIS_URL` + sticky sessions obligatoires (storages NiceGUI = fichiers locaux par défaut).
- **Service worker** : le head appelle `reg.update()` à chaque chargement pour que le nouveau `CACHE` soit repris dès le premier reload (sinon les navigateurs ne re-valident sw.js que toutes les ~24 h et les users gardent l'ancien CSS/JS après un déploiement) ; `/sw.js` est servi en `Cache-Control: no-cache` + `Service-Worker-Allowed: /`. Symptôme « mon fix ne change rien, sauf en Ctrl+Shift+R » = SW qui sert un asset périmé (voir bullet précédent).

## 4bis. Consolidation v7.47 (fail-fast, Alembic, payloads, CI)

- **Fail-fast secrets** : `app.bootstrap.validate_runtime_secrets` refuse de démarrer avec `JWT_SECRET` par défaut/faible (<32) OU `SEED_ADMIN_PASSWORD` par défaut ('admin'). Opt-out dev : `INSECURE_DEV=1`.
- **Migrations Alembic** : le schéma est versionné dans `backend/migrations/` (baseline = 0001). Au boot, `ensure_schema()` lance `alembic upgrade head` (connection réutilisée, advisory lock). Toute évolution de schéma = nouvelle révision, jamais de DDL ad hoc. **Cibles Makefile (v7.64)** : `make migration msg="..."` génère une révision VIDE dans le conteneur backend (`uv run alembic revision -m`), `make migrate` applique (`upgrade head`, le boot le fait aussi), `make migrate-history` affiche la chaîne. Procédure : éditer le modèle → `make migration msg=...` → remplir upgrade()/downgrade() de façon IDEMPOTENTE (inspecter les colonnes existantes, `batch_alter_table`) → rebuild/restart backend.
- **Avatars** : `UserOut` ne transporte PLUS le base64 (`has_avatar: bool` + `avatar_version: int`). Image via `GET /users/{id}/avatar` (self ou admin). Frontend : routes proxy `/avatar` et `/users/{id}/avatar`. `GET /users` paginé (`limit` ≤ 500, `offset`) ; le frontend boucle par pages de 200.
- **SSE seq global** : sur Postgres, `notify_event` tire le seq de la séquence `infra_event_seq` DANS la transaction et l'embarque dans le payload (`_seq`) → ordre cohérent multi-réplicas. `_fanout` utilise le seq embarqué, fallback compteur local (SQLite/anciens réplicas).
- **/health** : vérifie la DB (503 `database: unreachable` si KO). Healthchecks compose backend + frontend.
- **X-Forwarded-For** : honoré UNIQUEMENT si le peer TCP est dans `TRUSTED_PROXIES` (CIDRs, défaut = ranges privés). Sinon IP peer directe — un XFF spoofé ne peut plus tourner la clé du rate-limiter.
- **CI** : `.gitea/workflows/ci.yml` (v8.1, Gitea Actions — le projet n'est pas sur GitHub) : job `quality` (compileall + `scripts/check_i18n.py` + ruff + pytest) + job `e2e` (stack compose + Playwright, smoke à chaque push/PR, full via workflow_dispatch `full=true`). Cibles locales identiques : `make gate` / `make gate-full`.
- **Tests** (`backend/tests/`, SQLite in-process) : `test_secrets.py` (fail-fast), `test_auth_security.py` (rotation refresh + replay → révocation, rate-limit 429), `test_sse_events.py` (seq monotonic, ring, replay Last-Event-ID, _resync), `test_users_avatar_pagination.py` (pas de base64 dans UserOut, route avatar accès-contrôlée, pagination), `test_health.py` (200/503).

## 4ter. Makefile & déploiement (v7.47)

**Tests** (le gate CI, jouable en local) : `make test` (tout), `make test-backend` (pytest, SQLite in-process, `uv sync --extra dev` automatique), `make test-frontend` (compileall + check i18n), `make check` (gate CI exact).

**Dev sans Docker** : `make dev-backend` (uvicorn reload, `INSECURE_DEV=1`), `make dev-worker`, `make dev-frontend`.

**Swarm** : `make swarm-init` → `make swarm-deploy` (`docker-stack.yaml`) → `make swarm-scale BACKEND=5 WORKER=8` → `make swarm-ps` / `swarm-logs` / `swarm-remove`. La stack Swarm utilise des images d'un registre (`REG`/`TAG`), Traefik avec TLS ACME + sticky sessions cookie, Postgres épinglé `node.labels.db==true`, update `start-first` + rollback auto. Les images se build/push avec `docker buildx build --push -f backend/Dockerfile .`.

**README** : section « Démarrage » réécrite — mode minimal dev (4 commandes, secrets obligatoires dans `.env`) + mode Swarm scalé complet (prérequis, étapes, garde-fous sticky/Postgres/overlay). S'y référer plutôt que le dupliquer.

## 5. Déploiement & commandes utiles

```bash
docker compose --profile keycloak up -d --build   # déploiement complet
make rebuild                                      # rebuild complet (make up / make test / make help)
docker compose logs -f backend | grep -i sse      # observabilité SSE
curl -N -H "Authorization: Bearer <TOKEN>" http://localhost:8000/events   # test SSE brut
```

## 6. Règles de conduite pour l'agent

1. **Diagnostiquer avant de fixer** : exécuter le protocole §3 dans l'ordre et consigner les résultats avant toute modification.
2. **Changements ciblés** : edits chirurgicaux, pas de refactor opportuniste. Ce projet évolue par petites versions vérifiées.
3. **Toujours valider** : `compileall` + check i18n après chaque modification.
4. **Ne pas toucher** au mécanisme replay (`Last-Event-ID`, ring buffer, `_resync`) sans raison prouvée.
5. **Contexte utilisateur** : l'admin s'appelle Nicolas ; il teste en conditions réelles avec OIDC/Keycloak ; les symptômes qu'il rapporte sont observés en prod docker compose, pas en dev SQLite.

---

## 7. Contexte métier (DCIM/CMDB + multi-tenant) — source de vérité produit

**Le but de l'application** : gérer des infrastructures localisées dans plusieurs datacenters, puis les interroger (collecte), avec une visibilité par client (multi-tenant), une facturation de la colocation, des certificats et des secrets par tenant.

### 7.1 Le monde physique (DCIM)
- Hiérarchie : **sites géographiques → salles/datacenters → baies → objets rackés** (serveurs, switchs, baies de stockage, bandeaux fibre).
- **Catalogue de modèles** (baies ET équipements) portant les caractéristiques techniques : baies = nb U (42U/48U…), largeur, profondeur, nb de voies électriques, verrouillage porte ; équipements = hauteur U, largeur, profondeur, nb alimentations, puissance. **Création facile = clone + modif** (`POST /dcim/{rack,device}-models/{id}/clone`).
- Chaque objet a : **coût d'acquisition** (opérateur), **documents liés** (devis, bon de commande, maintenance → table polymorphe `attachments`), **propriétaire**.
- **Ownership mixte (point clé utilisateur)** : un objet racké appartient à l'OPÉRATEUR… ou à un TENANT (colocation : le client dépose son matériel et loue l'emplacement). D'où `owner_type ('operator'|'tenant')` + `owner_tenant_id` sur `racks` ET `devices`. `owner_type=tenant` sans `owner_tenant_id` → 422. **Pas de FK sur owner_tenant_id** : la table `tenants` n'existe pas encore (phase D) — comme `activity_events.session_id`, la contrainte viendra avec la phase multi-tenant.
- Placement : U 1-based bottom-up, `rack_position_start` ; le backend **refuse les débordements (422) et les chevauchements (409)** — occupabilité d'une baie : `GET /dcim/racks/{id}/occupancy`.
- Statuts : racks `active|reserved|decommissioned`, devices `active|stock|maintenance|decommissioned` (`stock` = non racké, sans rack_id).
- Le coût D'ACQUISITION (opérateur) ≠ le coût FACTURÉ (client) : deux notions distinctes ; le facturé vivra dans `contracts`/`contract_lines` (phase A-bis).

### 7.2 Infrastructures & collecte (phases B/C)
- Une **infrastructure** = un ensemble d'objets + type/nom/infos d'accès ; les **jobs/workers existants** (registre `@register`, queue `SKIP LOCKED`) exécuteront des **modules collectors** : VMware, Proxmox, OpenStack, Harvester/Rancher, Kubernetes, et iDRAC/iLO (santé, défauts, infos techniques). La conso électrique iDRAC alimentera la facturation mesurée.

### 7.3 Multi-tenant (phases D–H)
- **Objets découverts** (VMs, clusters) visibles seulement par certains tenants ; idem certificats HTTPS/domaines (ACME par tenant), secrets/mots de passe (par tenant), actions VM (start/stop/snapshot) avec permissions par tenant.
- **Arbre organisationnel par tenant** : organisation → entités (directions) → services/secteurs → équipes → users.
- Design validé : **shared schema** (tenant_id partout), deux domaines de tenancy (physique opérateur global vs virtuel/découvert par tenant), JWT claim `tid`, TenantContext + clause de base ORM (`with_loader_criteria`), mauvais tenant → 404, rôle `platform_admin` au-dessus de `admin`.

### 7.4 Feuille de route validée
**A. DCIM physique + ownership** (IMPLÉMENTÉ v0.2 : tables `sites/rooms/rack_models/device_models/racks/devices/attachments`, révision `0002_dcim`, API `/dcim/*` avec DELETE en cascade soft (unrack → stock, modèles 409 si utilisés), migration `0002_dcim.py`, tests `test_dcim.py`, seed `scripts/seed_dcim_example.py` / `make seed-dcim` ; **frontend v7.50 → v7.52 : `/dcim` = overview SEUL** (KPI+occupancy, plus d'onglets sur cette URL) ; les anciens onglets sont des SOUS-PAGES (`/dcim/sites`, `/dcim/racks`, `/dcim/devices`, `/dcim/models`) exposées dans la nav-bar via `add_nav_branch` (pattern treeview du Demo-3 : parent = overview, enfants = sections ; **les branches démarrent CLOSED et l'entrée de chaque enfant porte un callback `expand` (`_open`) : `apply_highlight` l'appelle — un deep link sur une sous-page (`/dcim/racks` tapé en barre d'adresse, reload, navigation) OUVRE son parent sinon la sélection de l'URL courante est INVISIBLE derrière un menu replié (v7.66) ; le toggle manuel survit (expand ne joue qu'au moment du surlignage, jamais au tick) ; `dcim_content.content(page=...)` ne construit que la section demandée, `state['tab']=page` pour le refresh SSE, KPI strip sur l'overview uniquement — `kpis.refresh()` est gardé par page sinon refresh d'un refreshable jamais instancié) ; sites+salles, baies avec élévation U-map, équipements filtrables, catalogues avec clone, documents par équipement ; refresh SSE `dcim_changed` → `dcim_refresh_counter` (poll 0,5 s + fallback 30 s), écritures admin-only au build + re-check backend, proxy `/dcim-attachment/{id}` pour les téléchargements ; **v7.51 : vue graphique de baie** (`_rack_visual` : élévation façade/arrière côte à côte, drag & drop HTML5 natif des équipements entre U — blocs `draggable` + slots `dragover.prevent`/`drop`, l'U visé devient l'U supérieur, re-validation backend (fit/overlap 409/422) ; photos de modèle `image_front`/`image_rear` en attachments, affichées en fond des blocs et panneau baie, proxy `?inline=1` pour `<img>`, dialog Photos dans l'onglet Modèles ; panneau stock draguable vers un U libre) → **B. Infrastructures & infos d'accès** → **A-bis. Contrats & facturation** (`contracts`, `contract_lines`, `invoices` générées par job CRON mensuel via le scheduler existant) → **C. Collectors** (VMware, Proxmox, OpenStack, Harvester/Rancher, k8s, iDRAC/iLO) → **D. Tenancy + orga** (tenants, arbre orga, FK rétroactive sur owner_tenant_id) → **E. Visibilité objets + physique loué** → **F. Certificats ACME** → **G. Secrets** → **H. Actions & permissions**.

### 7.5 Conventions DCIM du code
**v7.65 — Persistance de la vue DCIM par user + pan d'arrière-plan du plan + splitters à repli + poignée sidebar full-height + fix SW « CSS périmé »** :

- **Persistance de la vue DCIM par utilisateur** : `persist_dcim_state(state)` / `restore_dcim_state(state, cache)` (`views/dcim/common.py`) — clé ui_prefs `dcim-view` = `{site, room, rack, stock, filter_room, mode, collapsed_sites, collapsed_rooms}` ; appelée aux select/deselect/toggle/changement-de-mode/clic-baie de sites.py et plan.py ; restore au build de `sites_tab` (avec `pending_fly` pour la carte Leaflet). **Mode PAR TYPE d'objet** : prefs `dcim-mode-room` / `dcim-mode-rack` / `dcim-mode-stock` (+ miroir legacy `dcim-middle-mode`) — `_set_middle_mode` persiste selon le kind courant, le restore valide le mode pour le kind restauré, garde-fou middle_pane (stock sélectionné sans `stock_sel` → plan/carte). **Re-clic sur une ligne stock déjà sélectionnée = on RESTE dessus** (comme une baie) : la branche stock de `_row_click` appelle toujours `_select_stock` (avant : 2e clic déselectionnait → incohérent avec les baies). Test : `scripts/e2e/test_dcim_view_persist.py` (34 checks, fixtures `zz-persist-*` auto-créées sur la salle dimensionnée). **PIÈGE E2E : après `page.reload()`, `dcim-view` se restaure tout seul → cliquer la ligne déjà sélectionnée la DÉSELECTIONNE (toggle) — lire le flag avant de cliquer.** `open_admin` reset les ui_prefs par `PUT /me/ui-prefs` AVANT le login navigateur (`sidebar-width=240`, `dcim-view=None`, `dcim-mode-*`, `dcim-collapsed-*-sites/racks=False`) — **le PUT est un MERGE superficiel** (backend users.py) : une clé non listée (ex. `sidebar-width` laissée à 56 par un run interrompu) survit au reset et fait échouer le scénario suivant dès le démarrage → **toute pref d'état UI utilisée par un test doit être épinglée ici**.
- **Vue stock = 3 cartes TOUJOURS rendues** (sites.py `stock_view`, v7.65) sous l'en-tête de section (icône + NOM DU STOCK + badge compte + salle · site — le titre de carte a été SUPPRIMÉ, clé `dcim.stock.view.in` retirée) : `.stock-card-in` (contenu du stock), `.stock-card-others` (NOUVEAU : les autres stocks du même site, lignes cliquables → `_select_stock`, clé `dcim.stock.view.others` / `..._empty`), `.stock-card-loose` (« Pièces détachées libres ») — testé vide inclus. **Teintes de cartes = couleurs de sélection des lignes treeview** (constantes `STOCK_SEL_TINT = rgba(34,197,94,.18)` / `SITE_SEL_TINT = rgba(59,130,246,.20)` dans dcim_assets, à synchroniser avec les règles `.stock-sel-flag` / `.site-sel-flag` de `_DCIM_TABLE_STYLE`) : carte du stock = vert, carte autres stocks = bleu, carte loose = ambre `LOOSE_ZONE_TINT`. Inline `background: … !important` obligatoire (`.card` force son background en `!important`). Tests : `test_stock_view.py` (31 checks, dont computed backgroundColor des 3 cartes + navigation par clic). **Chaque carte affiche le CONTENU équipements en tree-table** (v7.65) : helper partagé `_cat_rows(devs, action)` dans `stock_view` (lignes plates groupées par catégorie pliable, `collapsed_stock_cats`, colonnes name/info/actions) rendu par `_dev_tree(devs, action, css)` via `tree_table` + slot `_TREE_ACTIONS_SLOT` — carte verte : devices du stock avec action `remstock` (remove) ; carte bleue : UNE SECTION TABLE PAR STOCK (ligne `kind='stock'` cliquable → `_select_stock`, `row_class='cursor-pointer'`, devices `kind='sdev'` indentés dessous, read-only) ; carte ambre : loose avec action `addstock` (add). L'ancienne rangée `_dev_row` a été supprimée. **Déplacement de stock en stock (v7.65)** : chaque ligne équipement des 3 cartes est DRAGGABLE (admin) et chaque carte/section est une DROP TARGET — `tree_table` supporte `'draggable': True` sur une row (le slot nom pose `:draggable` + émet `rowdragstart`) ; `_drop_target(el, sid)` pose `stock-drop-target` + `data-stock=<id>|"loose"` + `dragover.prevent`/`drop` → `_drop_dev(sid)` PATCH `stock_id` (None = loose, undo push_edit, le backend re-vérifie la règle same-site 409). Bouton « + » (`addstock`) sur les lignes des autres stocks = vers le stock sélectionné ; « remove » (`remstock`) sur la carte verte = vers loose. Highlight au survol : `_STOCK_DND_JS` + `_STOCK_DND_CSS` installés au build de la page (listener délégué guardé `__stockDndJs`, `setData` dans dragstart — OBLIGATOIRE sous Firefox pour démarrer le drag — ring vert `.stock-hl` en box-shadow inset car les cartes ont un background inline !important). Carte bleue = UNE section wrappée `.stock-other-wrap` (drop target) PAR stock, chacune avec son propre tree_table. E2E : `_dnd()` dans test_stock_view.py dispatch des DragEvent synthétiques (dragstart sur la ligne source, sleep, dragover+drop sur la cible) + vérif API du stock_id ; piège `check(label, got, None)` = test "truthy", pas `== None`. **Affordances curseur/cible (v7.65)** : le titre du stock est DANS la carte verte (`.stock-card-in .card-title` = nom + badge + salle · site, comme les titres des 2 autres cartes — l'en-tête externe a été supprimé) ; `.stock-cards .dcim-table tbody tr .row { cursor: default }` (les lignes catégorie gardent la flèche — `cursor` est hérité, d'où le !important implicite via spécificité), `.dcim-drag-dev { cursor: grab }`, `.cursor-pointer { cursor: pointer }` ; pendant le drag `body.dcim-dragging * { cursor: grabbing !important }` + `dropEffect='move'` dans le dragover ; la cible survolée prend `.stock-hl` = contour vert `outline: 2px solid #22c55e` + box-shadow inset (PAS de background : les cartes ont un inline !important) ; marge basse 8 px entre les tables par stock (`.stock-other-wrap { margin-bottom:8px }`).
- **Carte « pièces détachées libres » = ambre pastel partout** : constante partagée `LOOSE_ZONE_TINT = 'rgba(245,158,11,.10)'` dans `dcim_assets.py` (à côté de `SELECTION_COLOR`), utilisée par `rack_view.py` (loose_wrap du dialog d'assignation) et `sites.py` (`stock_view`, inline `background:{LOOSE_ZONE_TINT} !important` — le `!important` inline est OBLIGATOIRE car `.card` force `background: var(--bg) !important` dans global-css.css). Une zone = une couleur partout (v7.65). Check e2e dans `test_stock_view.py` (computed backgroundColor == `rgba(245, 158, 11, 0.1)`).
- **Pan d'arrière-plan du plan** (`_PLAN_JS`, dcim_assets.py) : mousedown sur `.room-plan-scroll` HORS `.room-plan-block`/`.room-edge` → pan (scrollLeft/Top suivent le delta, curseur grab/grabbing, seuil 3 px) ; `window.__planPanning` suspend l'ancre (record/apply) pendant le drag — sans ça l'observer se battait avec le drag (jitter quand le curseur sortait du cadre) ; UN anchor centre frais au mouseup, sur l'élément **re-requêté** (un rebuild SSE a pu détacher l'ancien) ; le clic qui suit un vrai pan est AVALÉ (`__swallowPlanClick` → `__planClickOnBlock=true`) pour ne pas désélectionner la baie/salle. Test : `scripts/e2e/test_plan_pan.py` (15 checks).
- **Splitters DCIM à REPLI — REMPLACE les clamps de v7.87** : `.plan-vsplit-left/-right` — DRAG resize 100 % client (min 48 = TREE_MIN/PANEL_MIN, clamp serveur 48) ; **CLICK = toggle mini(48) ↔ largeur précédente** (`colToggle(side, page)`) ; colonne repliée = strip 48 px avec `.col-restore-hint` (chevron centré, tooltip i18n `dcim.col.restore`), classe `plan-collapsed` rendue par le serveur depuis les prefs `dcim-collapsed-{left|right}-{page}` et maintenue par `__planSizeRow` (largeur ≤ 56 → classe retirée, wide → toggle). Persistance : `POST /dcim-plan-widths {side, page, collapsed, width?}` — collapse persiste le FLAG seul (garde la vraie largeur), restore persiste les deux. **PIÈGES : ne jamais resize un élément à 0 pour « lire » sa largeur (utiliser `colEl(side)`) ; mesurer l'état de repli AVANT le 2e clic de toggle** (sinon on mesure l'état déjà basculé). Test : `scripts/e2e/test_splitters.py` (17 checks : persistance au reload, clic sur le strip, centrage du hint < 8 px, drag + persist).
- **RÈGLE E2E GÉOMÉTRIE** : un scénario ne doit JAMAIS dépendre des tailles persistées (`dcim-tree-width-*`, `dcim-panel-width-*`, `dcim-collapsed-*`, `dcim-plan-height`, `sidebar-width` — polluées différemment en dev et en CI) ni supposer qu'une baie seed est placée (une baie non placée n'a PAS de bloc sur le plan) : zoom adaptatif jusqu'à l'overflow suffisant dans les DEUX axes puis deltas de drag EXACTs (sinon clamp au max scroll → faux FAIL « 33 au lieu de 160 ») ; point de pan scanné hors de tout `.room-plan-block` et RE-scanné après chaque pan (le canvas a bougé sous les coordonnées viewport fixes) ; baie placée garantie (fixture `zz-*` via API sur `free_spot()`, cleanup en `finally`).
- **RÈGLE E2E « clic perdu après reload » (vu en CI sur test_middle_mode_memory étape 7)** : un événement émis pendant la tempête de rebuilds qui suit un `page.reload()` peut être lâché par NiceGUI — le clic « réussit » côté DOM (bouton trouvé) mais aucun handler serveur ne tourne. **Après un reload, attendre l'état attendu (`wait_for_function`) plutôt qu'un sleep fixe, et ré-essayer le clic UNE fois** si l'état n'est pas atteint.
- **SW « CSS périmé » (v7.65)** : cause racine et fix dans §4 — entrées d'assets clavetées par pathname dans `sw.js`, `CACHE` = `nicestack-v7.65.0`.
- **Carte : codes de sélection (v7.65)** : plus d'anneau pointillé d'identité autour des épingles salle/datacenter (encombrement visuel — la couleur de kind reste sur l'icône + le libellé de l'épingle) ; le halo de sélection salle/datacenter est un anneau PLEIN **rouge doux unique** `SELECTION_COLOR = '#ef4444'` (dcim_assets.py) pour les deux kinds — volontairement DISTINCT du rose du pin de recherche `#e11d48` pour que les sélecteurs e2e ne se télescopent pas (`test_map_search` compte les paths `#e11d48`, `test_map_move_undo` matche le halo `path[stroke="#ef4444"]:not([stroke-dasharray])`). À la sélection d'un SITE (pas d'épingle/halo propre), son **cercle de zone pointillé violet est rempli en violet semi-transparent** (fill-opacity **0.18**, 0.03 sinon, weight 2 vs 1.5) — c'est l'indicateur de sélection du site. Le redraw live des zones à la sélection passe par `_redraw_zones(m, zoom)` appelé des chemins live de `_select_site`/`_select_room` (le moveend ne redessine les zones que si la signature zoom/layout a changé). Test : `scripts/e2e/test_map_selection_style.py`.
- **Carte : clic sur les ÉTIQUETTES = clic sur l'icône (v7.65)** : les tooltips Leaflet sont `pointer-events: none` par défaut, donc un clic sur une étiquette atteint DÉJÀ la carte — il manquait le hit-test serveur. Salles : la zone de hit d'une salle n'est PAS un grand cercle (qui avalerait l'étiquette du site au-dessus) mais le **cercle de l'épingle + une BOÎTE à droite** (`-8 < dy < 24`, `0 < dx < 20 + largeur estimée du label`) — `state['map_room_hit'][id] = 12 + len(name)*6.2` renseigné dans `_cluster_layers_draw`. Sites (pas d'épingle) : hit-test sur l'**ancre de l'étiquette** (`state['map_site_labels'][id] = (lat,lng)`, rayon 42 px), placé APRÈS les clusters dans `_map_click` : clic = `_select_site(fly=True)` (chemin live si la carte est déjà affichée), re-clic sur l'étiquette du site sélectionné = `_deselect_site()` (toggle, comme sa ligne d'arbre). Ctrl+clic sur une étiquette de salle démarre/termine un déplacement comme l'épingle. En e2e, cliquer une étiquette = vrai `page.mouse.click(x, y)` au centre du rect du tooltip (`pointer-events:none` → `locator.click()` échouerait au hit-target check). Tests : `test_map_selection_style.py` (16 checks).
- **Carte : PAS de recenter/re-zoom si l'objet sélectionné est DÉJÀ visible (v7.65)** : la taille réelle du viewport Leaflet est rapportée par `_MAP_SIZE_JS` (sites.py, installé avec `ui.run_javascript` au build de la carte — ResizeObserver sur `.dcim-map-wrap .leaflet-container` + `resize` fenêtre, debounce 250 ms, attach retry 40×250 ms car l'élément arrive tard) → `POST /dcim-map-size` (main.py, clamp 0..4000) → pref `dcim-map-size` `{w,h}`. `_map_size_px()` / `_map_visible(lat,lng,zoom,margin=30)` / `_zone_visible(site_id,zoom)` (sites.py, comparaison en px Web-Mercator `_mercator_px` vs le centre de `state['map_view']`) disent si l'objet est dans le viewport. Règle dans `_select_room`/`_select_site` : le fly (`flyTo`/`pending_fly`/`map_view`) est SKIPPÉ seulement si l'objet est visible **ET** le zoom courant ≥ zoom cible (à zoom faible tout est « visible » mais illisible/clusterisé — le fly a quand même lieu pour zoomer) ; sinon comportement historique. Si la taille ou la vue est inconnue → `False` (comportement fly conservateur). Conséquence test : les positions écran des labels normalisées par le CENTRE du conteneur carte sont stables (±4 px) à la sélection d'un objet visible — attention le switch panneau plan↔carte DÉPLACE/RESIZE tout l'élément carte (haut/gauche/centre bougent) SANS pan/zoom : ne JAMAIS comparer des coordonnées viewport brutes. Test : `scripts/e2e/test_map_nofly.py` (13 checks : room visible → 0.4 px, site zone visible → 0.0 px, room hors écran → fly à ≤140 px du centre).
- **Carte : un clic carte ne rebuild PAS le Leaflet (v7.65)** — le flash « tuiles grises puis contenu » venait du fait que tout changement de sélection repartait dans `middle_pane.refresh()`, qui recrée `ui.leaflet`. Fix structurel : le toggle Carte/Plan/Stock est extrait dans son PROPRE refreshable `middle_toggle` (placé juste au-dessus de `middle_pane` dans `.plan-space` — les sélecteurs e2e `.plan-space .q-btn-toggle` continuent de matcher), et sa ligne est TOUJOURS rendue avec `min-height: 30px` (vide quand aucune salle sélectionnée) pour que le conteneur carte garde une taille STABLE (sinon l'apparition/disparition du toggle resizait la carte et Leaflet re-panait la vue de moitié du delta — mesuré 13 px). Les branches "live" de `_select_room` / `_select_site` / `_deselect_site` sont désormais prises dès que la carte est déjà affichée et reste en mode 'map' (`prev_mode == 'map'`, `m.is_initialized`) — SANS exiger `fly=True` ni `prev_room is None` : halo/zone redessinés en place (`_drop_halo()` + `_halo_layer` + `_redraw_zones`), flyTo seulement si `target` non None ET `fly`, puis `middle_toggle.refresh()` et AUCUN `middle_pane.refresh()`. `_select_site` live droppe aussi le halo d'une salle précédente. Tous les appels restants à `middle_pane.refresh()` sont précédés de `middle_toggle.refresh()`. Proxy e2e du non-rebuild : le `_leaflet_id` du `.leaflet-container` est stable à travers les clics (label salle, label site, sol vide). Piège e2e : la boîte de RECHERCHE carte recouvre le HAUT de la carte — un clic sur une pastille de label site située dessous atterrit dans l'input (`elementFromPoint` = `INPUT.q-field__native`), pas sur la carte ; le test pan d'abord la carte de 100 px vers le bas et scanne les points de la pastille pour ne cliquer que ceux dont `elementFromPoint.closest('.leaflet-container')` matche. Tests : `test_map_click_live.py` (17 checks), régressions `test_map_nofly`, `test_map_selection_style`, `test_select_zoom_stable`, `test_middle_mode_memory` toutes PASS.

**Plan de salle 2D (v7.68, option B)** : `/dcim/racks` affiche au-dessus de la table un PLAN TOP-DOWN de la salle sélectionnée (filtre Salle) — grille métrique (pas 1 m, 5 m si trop dense), cotes `largeur × longueur`, baies = blocs div absolus sur un SVG de fond (couleur par statut, marqueur face avant selon `rotation`, 0 = face au sud). Une salle sans dimensions affiche une carte « Décrire la salle » (`_room_dims_dialog` → PUT /dcim/rooms, révision `0007_room_plan`) ; le dialog salle de /dcim/sites porte AUSSI les 3 champs l/L/h. **Interactions** : clic bloc → sélection bidirectionnelle avec la table (flag `rack-sel-flag`, même CSS `:has` que sites/salles, re-clic = déselection) ; drag & drop HTML5 (pattern U-map) → PATCH x/y CENTRÉ sous le curseur, clampé dans la salle, le backend arbitre (422 débordement / 409 chevauchement — `_check_placement`, empreinte du MODÈLE width_mm/depth_mm permutée à 90/270, baies qui se TOUCHENT autorisées) ; **double-clic = rotation +90°** ; **clic droit = dialog add-rack pré-rempli X/Y** + salle pré-sélectionnée ; bande de chips « non placées » draggable vers le plan. **Les coordonnées pixel** : les events dom NiceGUI ne portent PAS offsetX/offsetY → listeners delegated capture en JS (`_PLAN_JS` via **`ui.run_javascript` et PAS add_body_html** : les balises `<script>` injectées en MI-SESSION ne s'exécutent JAMAIS — mesuré : le script était dans le DOM mais `window.__planEvt` undefined ; garde `__planJsInstalled` anti-empilement) qui stockent `window.__planEvt` ; les handlers async (`await ui.run_javascript('window.__planEvt')`) la lisent AVANT l'emit. Colonnes : `rooms.width_m/length_m/height_m` + `racks.x_m/y_m/rotation` (toutes nullable, x/y TOUJOURS en paire, `None` = non placée). **Compléments v7.69** : (1) **PLACEHOLDER de hauteur fixe** quand aucune salle n'est sélectionnée (la carte ne disparaît plus — la table ne saute plus) ; (2) **GUIDES DE DISTANCE** : la baie sélectionnée affiche ses 4 écarts aux murs (lignes pointillées bleues + libellés en m, SVG overlay `pointer-events:none`) ; (3) **MAGNÉTISME (`_snap`)** : au dépôt, la baie s'aligne automatiquement (< 0,25 m) sur les MURS et les bords des AUTRES baies — rangées, colonnes et collage dos-à-dos gratuits (candidats = chaque paire d'arêtes) ; (6) **CTRL+Z SUR LE PLAN (v7.72)** : pile `state['rack_undo_stack']` — `_push_undo(rack)` capture la position AVANT le changement (appelé par `_plan_drop` ET `_rotate_rack`, un drop au même endroit ne pousse rien) ; `ui.keyboard` propre à la page racks (les keyboard vivent par page : celui de la carte sites ne coexiste pas) → `_undo_rack_move()` pop et re-PATCH (x/y/rotation, y compris NULL = une baie ramenée à « non placée ») ; toasts `move_undone`/`nothing_undo` réutilisés. (10) **Anti double-rendu du plan (v7.76)** : TROIS sources de flash après un dépôt/resize, toutes corrigées — (a) le CLICK que le navigateur émet juste après mouseup sélectionnait la baie et RE-RENDAIT AVANT que le PATCH asynchrone du move ne termine (ancien-puis-nouveau) : un vrai drag (>3 px) AVALE son clic (listener capture `__swallowBlockClick`, stopPropagation — le move sélectionne lui-même la baie ; un double-clic n'est pas affecté, ses clicks ne bougent pas) ; (b) le mouseup RÉEL et le mouseup SYNTHÉTIQUE atteignaient tous deux le handler → deux PATCH concurrents → deux renders : le JS sauvegarde/nullifie `__planMove` en CAPTURE (les consommateurs du mouseup réel ne voient rien) et ne la restaure que pour le dispatch synthétique (consommateur unique) ; (c) le SSE qui suit toujours un changement local re-rendait à l'identique : **`_refresh_views` est gardé par SIGNATURE** (`_views_sig` : dims salle + positions/rotations/statuts des baies + sélection + zoom + arbre plié + hauteur espace — inchangé = zéro rebuild, mesuré « SKIPPED ») ; le resize de salle patch AUSSI l'entrée `cache['rooms']` (le plan lit la salle du cache — sans ça le refresh local rendait les ANCIENNES dimensions, le correctif n'arrivant qu'avec le SSE). (9) **Fixes d'UX v7.75** : (a) le badge de dimensions suit le CURSEUR (`position:fixed`, recréé sur body — un badge épinglé au coin de l'espace plan était INVISIBLE car l'utilisateur regarde le bord qu'il tire) ; (b) **PLUS de décalage d'origine dans la preview gauche/haut** — le marginLeft/Top négatif poussait le rectangle hors de la zone scrollable (moitié coupée, rattrapable par aucun scroll) : la preview montre la TAILLE ancrée top-left, le re-render final après mouseup replace tout correctement ; (c) **affordance de la rotation** : tooltip sur chaque bloc (« Double-clic : pivoter de 90° (face avant) ») + champ « Face avant » (0/90/180/270°) dans le dialog d'édition de baie — la rotation oriente la FACE AVANT de la baie (barre sombre sur l'arête du bloc ; 0° = vers le bas/sud du plan) pour aligner des rangées (allées chaudes/froides) ; à 90/270° l'empreinte s'échange (0,6×1 m ↔ 1×0,6 m). (8) **LIVE pendant les drags (v7.74)** : les blocs baies utilisent un drag SOURIS (mousedown/mousemove/mouseup) et **PLUS le DnD HTML5** — un drag HTML5 n'émet JAMAIS mousemove, aucune prévisualisation live n'aurait été possible ; les chips « non placées » gardent le DnD (drop → `_plan_drop` → `_apply_rack_move`). Pendant le drag d'une baie : le bloc suit le curseur + **GUIDES DE DISTANCE LIVE** (SVG overlay `.plan-live-guides` dessiné en JS à chaque mousemove, 4 lignes + libellés m, supprimé au mouseup ; id/empreinte de la baie lus via **custom properties CSS `--plan-id/--plan-fw/--plan-fd`** sur le bloc — le JS lit getComputedStyle). Pendant le drag d'un bord : **BADGE DE DIMENSIONS LIVE** (`#plan-size-badge`, « 15.4 m × 9.0 m », masqué au mouseup) + preview du rectangle (marginLeft/Top négatif pour les bords gauche/haut). **Bords GAUCHE/HAUT = déplacement de l'ORIGINE** : la salle change de taille ET toutes les baies placées sont décalées de `shift = val - old` (positions relatives conservées, aucun chevauchement possible), clamp au bord proche des baies (droite/bas = emprise max, gauche/haut = old - coord min). (7) **Compteur d'éléments dans la carte baie (v7.93)** : le bloc résumé de la carte baie du panneau (Salle / Site / Position) porte une 4e ligne « Éléments » = nombre d'équipements rackés (GET devices?rack_id, clé `dcim.rack.devices`) — rafraîchi par SSE via l'empreinte de placements de la `_views_sig` (v7.92), donc vivant même pour les assignations faites ailleurs.

**v8.25 — VRAIE cause du « champ adresse pas multiligne » : le design-system plafonnait les textareas à 36px** :

- Le bug remontait DEPUIS v8.22 sans cause visible : la règle dense
  `.q-field--outlined .q-field__control { min-height: 36px; height: 36px
  !important }` s'appliquait AUSSI aux `q-textarea` — la textarea native
  (200-290px, autogrow) DÉBORDAIT de son conteneur de 36px et se dessinait
  PAR-DESSUS le footer (« single-line + chevauchement du bouton »). Le
  `min-height: 96→116px` de v8.23 ne faisait que GRANDIR l'overflow :
  mesurer la textarea NATIVE seule mentait (hauteur correcte), seul le
  q-field révélait 36px. **Probe** : mesurer `fld = ta.closest('.q-field')
  .getBoundingClientRect().height` ET `save.getBoundingClientRect().top >=
  ta.getBoundingClientRect().bottom`, jamais la native seule.
- **Fix (global-css.css)** : exemption des textareas du cap dense —
  `.q-field.q-textarea`, son `__control` et `__control-container` en
  `height: auto !important` (re-compose avec le contenu, comportement
  Quasar natif restauré) + `__native` en min-height 3×1.5em,
  line-height 1.5, padding 6px (le dense forçait 36px de line-height).
  Bénéfice global : TOUTES les textareas (jobs params, design-system
  rows=3, dialogs) retrouvent leur hauteur ; le sélecteur doit garder
  une SPÉCIFICITÉ ≥ aux règles dense (les !important se départagent
  par spécificité, `.q-field--outlined.q-field--float` = 0,3,0 : le
  préfixe `.q-field.` suffit car la règle vient APRÈS dans le fichier).
  La règle `.address-area` devient `.q-field.q-textarea.address-area
  .q-field__native { min-height: 116px !important }` (0,4,0).

**v8.24 — L'adresse passe des SITES aux SALLES (refonte du modèle physique)** :

- **Un site = un groupement logique** : il n'a plus NI `address` NI
  `latitude/longitude` (colonnes DROPPÉES, révision `0012_room_address`,
  chaînée après `0011_password_tenant`). La SALLE porte l'adresse ET son
  propre point GPS. **Migration** : backfill AVANT le drop — chaque salle
  récupère l'adresse + le point de son site (COALESCE, sous-requêtes
  scalaires : `UPDATE ... FROM` n'existe pas en SQLite) ; les garde
  **sont PAR COLONNE** (le baseline n'a jamais `sites.address`, une
  sous-requête sur une colonne absente fait ÉCHOUER le SQL — le SQL
  n'est pas paresseux), puis drop idempotent par inspection des
  colonnes existantes.
- **Geocoding déplacé vers les rooms** (`_geocode_room`) : une salle
  créée/éditée sans GPS mais avec adresse est géocodée (Nominatim,
  coords explicites gagnent toujours, PAS de re-geocode si la salle a
  déjà un point). L'HÉRITAGE « la salle hérite du point du site » est
  SUPPRIMÉ : une salle sans GPS n'est simplement pas sur la carte.
- **SiteCreate/SiteUpdate = `extra='forbid'`** : un client périmé qui
  envoie encore des coords de site reçoit un 422 FRAPPE AUX PORTES
  plutôt qu'un drop silencieux (pydantic ignore les extras par défaut).
- **Frontend** : le dialog site = champ Nom SEUL ; le dialog/panneau
  salle portent l'adresse (textarea `address-area`, recette v8.23) ;
  `_site_coords` SUPPRIMÉ (plus de fallback site dans `_room_coords`) ;
  clic droit SANS sélection = toast « sélectionner un site d'abord »
  (la salle est l'entité physique, le site se crée via le bouton) ;
  clic droit AVEC site sélectionné = dialog salle pré-rempli + adresse
  reverse-géocodée en arrière-plan (pattern loading-then-fill) ; les
  branches « move sites/Ctrl+Z sites » mortes retirées (`site_markers`
  n'existait plus). Site sans salles : absent de la carte, pas une
  erreur (`_zone_view` → None, le halo site ne s'affiche pas).
- **E2E garde-fous mis à jour** : `test_map_move_undo` crée le site SANS
  address/coords ; backend `test_room_geocoded_from_address` +
  `test_site_is_a_pure_group` ; seed : l'adresse « ZAC des Serveurs »
  vit sur la Salle A1 (le backend la géocode, l'exemple reste épinglé).

**v8.23 — FIX tuiles Leaflet après drag splitter + champ adresse 3 lignes** :

- **Tuiles manquantes (cause)** : un drag de splitter ne modifie que des styles
  INLINE — or le MutationObserver de `_PLAN_JS` observe `childList` UNIQUEMENT,
  donc `__planSizeRow` n'était JAMAIS rappelé après un drag : Leaflet ne
  re-mesurait pas son conteneur (trackResize = window resize), les tuiles
  s'arrêtaient à la largeur d'init quand le drag ÉLARGISSAIT la carte. Deux
  fixes dans dcim_assets.py : (1) le `mouseup` du drag appelle
  `window.__planSizeRow()` (un resize-pass par drag) ; (2) le dispatch resize
  de `__planSizeRow` passe d'un test « hauteur changée » (qui ne tirait PAS au
  PREMIER dimensionnement, prevH vide) à une CLÉ DE DIMENSIONS
  (`__planDimKey` = hauteur de rangée + w/h de l'espace plan) : premier pass,
  changement de hauteur ET changement de largeur tirent chacun UN resize
  (garde anti-récursion conservée, clé posée AVANT le dispatch).
  **PIÈGE PROBE** : le conteneur Leaflet EST l'élément `.nicegui-leaflet`
  lui-même (`L.map(this.$el)` — pas de descendant `.leaflet-container`) ;
  vérifier la couverture = union des rects `.leaflet-tile-pane img` vs rect du
  conteneur.
- **Champ adresse site = vraie 3 lignes** : `ui.textarea` autogrow démarre à
  UNE ligne (Quasar IGNORE `rows` en mode autogrow) → une adresse courte se
  lisait comme un input simple. Fix CSS (global-css.css) :
  `.q-field.address-area textarea { min-height: 116px !important; }`.
  **PIÈGE CSS** : le design-system force
  `.q-field--outlined .q-field__native { min-height: 36px !important }` —
  deux `!important se départagent par la SPÉCIFICITÉ (pas l'ordre) :
  `.address-area textarea` (0,1,1) PERDAIT contre (0,2,0) ; le préfixe
  `.q-field.` (0,3,1) gagne. Quasar autogrow pose aussi des styles INLINE :
  seuls les `!important` les battent.

**v8.22 — /dcim/sites et /dcim/racks : largeurs de colonnes PAR PAGE, boutons panneau site, picto à gauche, textarea adresse** :

- **Largeurs de splitters SÉPARÉES PAR PAGE** : avant, UNE clé partagée
  (`dcim-tree-width` / `dcim-panel-width`) — étendre le panneau sur /dcim/sites
  redimensionnait /dcim/racks. Le JS de `_PLAN_JS` lit un MARQUEUR DE CLASSE
  posé sur la rangée par la page (`sites-page` / `racks-page`) au mousedown et
  POST `/dcim-plan-widths` avec `page` ; le serveur stocke/lit
  `dcim-tree-width-{page}` / `dcim-panel-width-{page}` (fallback sur l'ancienne
  clé partagée — un utilisateur existant garde ses réglages). Vérifié par probe :
  les drags sur une page ne touchent PAS les largeurs de l'autre.
- **3 boutons ne tiennent pas en ligne** (~270 px utiles dans un panneau 320) :
  le footer du panneau SITE passe en COLONNE pleine largeur (Ajouter une salle /
  Supprimer / Enregistrer, même `w-full`) ; le panneau SALLE garde la rangée
  justify-between (2 boutons tiennent). Probe : widthsEqual sur les 3 boutons.
- **Picto « Ajouter une salle » à GAUCHE du libellé** (cohérence avec les autres
  boutons) : Un `ui.button` avec label rend l'icône éventuelle via la prop
  `icon` à DROITE ; ici le bouton est créé SANS label et son contenu est
  ordonné à la main — `ui.html(_ROOM_BUTTON_ICON + '<span>' + label + '</span>')`
  dans un div flex `justify-start`. PIÈGE DE PROBE : ne pas chercher « le SVG du
  bouton est près du bord gauche du bouton » — le contenu q-btn est CENTRÉ,
  l'icône est seulement à gauche du LIBELLÉ. Check correct :
  `svg.compareDocumentPosition(leafLabel) & DOCUMENT_POSITION_FOLLOWING` +
  `svg.right <= leafLabel.left` (le label = span SANS enfant, sinon on attrape
  le wrapper `.q-btn__content` qui contient aussi le SVG).
- **Textarea adresse qui chevauchait le reste** : le handle navigateur des
  textarea (`resize` CSS) étire l'élément SANS décaler le layout — calque
  visuel seulement, d'où le chevauchement vu en image. Fix :
  `props('outlined dense autogrow')` + `style('resize:none;')` — autogrow
  fait GRANDIR la rangée (les champs en dessous descendent), plus de handle.

**v8.21 — Carte pleine hauteur/tuiles + FIX RESET des largeurs de colonnes** :

- **Le bug RESET** (rapporté sur les DEUX pages) : `__planSizeRow` portait un mécanisme
  `keep()/restore()` — il réimposait des styles inline capturés UNE FOIS par élément.
  Or NiceGUI/Vue RÉUTILISE les éléments DOM à travers les rebuilds refreshables : le
  `el.__sv` restait aux largeurs du PREMIER build — toute action (clic carte,
  sélection) rebuildait → `restore()` RESNAPPait les colonnes aux défauts juste
  après que le serveur eut patché les largeurs persistées. **keep/restore SUPPRIMÉ** :
  les styles serveur (backend de vérité) + les drags JS vivent sans couche de copie.
- **Bandes grises/tuiles manquantes en bas de carte** : Leaflet ne re-mesure son
  conteneur que sur window resize ; la rangée étant dimensionnée APRÈS le build
  (MutationObserver), les tuiles s'arrêtaient à l'ancienne hauteur. `__planSizeRow`
  DISPATCH un `window resize` quand la hauteur de rangée CHANGE, avec un GUARD DE
  RÉCURSION (`__planDispatching`) : `dispatchEvent` est SYNCHRONE et ce même
  handler écoute l'événement.
- **Fixtures E2E robustes aux données réelles** : ta base de dev a RENOMMÉ « Salle A1 »
  en « Datacenter A1 » → 3 scénarios hardcodaient le nom (StopIteration). Résolution
  dynamique `_room_with_dims` (première salle dimensionnée) ; `zz-dot` créé NON
  PLACÉ (le point vert se lit dans l'ARBE — pas besoin de coords, et un spot
  hardcodé fait 409 dès que la vraie base évolue) ; `zz-nudge` placé par SCAN
  FIRST-FIT avec MARGE 1 m (collé au mur, « flèche haut » est clampé = deltas faux).
  **RÈGLE FIXTURES : ne jamais coder en dur ni un nom, ni une position — la base de
  développement est vivante.**

**v8.20 — /dcim/sites final : actions dans le panneau, pleine hauteur, handle supprimé** :

- **L'arbre est une PURE BOÎTE DE SÉLECTION** (zéro bouton de ligne, pattern racks) :
  les actions vivent dans le PANNEAU — site sélectionné : [Ajouter une salle (picto
  SVG conservé) | Supprimer | Enregistrer] ; salle : [Supprimer | Enregistrer].
  **PIÈGE** : `_delete_room_flow`/`_delete_site_flow` sont ASYNC — un lambda
  synchrone `on_click=lambda: _delete_room_flow(room)` produit une coroutine JAMAIS
  attendue (silence total au clic) : toujours une closure `async def`.
- **Splitters réparés** : le JS de `_PLAN_JS` cible les SÉLECTEURS PARTAGÉS
  (`.plan-fullrow`, `.racks-tree-box`, `.props-panel`) — sites les porte DEUX fois
  (classes racks- historiques + alias sites-*) : resize des colonnes + persistence
  (dcim-tree-width/panel-width) + __planSizeRow (MutationObserver → pleine hauteur
  + empilement < 1000 px) marchent à l'identique sur les DEUX pages.
- **PLEINE HAUTEUR, handle de carte SUPPRIMÉ** : l'ancienne poignée + `_MAP_RESIZE_JS`
  + `POST /dcim-map-height` + les imports résiduels de `_MAP_RESIZE_JS` (main.py,
  common.py, dcim_content, devices, models, racks, rack_view — un import mort a fait
  crasher le conteneur en boucle) TOUT est retiré. La carte remplit sa colonne
  (flex) ; la hauteur de rangée mesurée continue de partir sur /dcim-plan-height
  (utilisée par le fit du plan racks — valeur homogène viewport).
- **Fidélité des tests, encore** : un `dispatchEvent` synthétique sur un q-btn du
  PANNEAU ne déclenche PAS son handler — `locator.click()` réel (règle v7.99
  étendue aux boutons Quasar, pas seulement aux lignes) ; et le check du bouton
  add-room doit s'exécuter PENDANT la sélection du site (sélectionner la salle
  ENSUITE échange la carte du panneau).

**v8.19 — /dcim/sites harmonisé sur le layout racks + distinction datacenter/salle** :

Layout [**arbre | carte | panneau**] comme /dcim/racks :
- **Arbre (340 px)** : COMPACT — nom / nb baies / actions ; les colonnes TYPE et
  ADRESSE disparaissent (l'ICÔNE porte le type, l'adresse vit dans le PANNEAU —
  une adresse dans 340 px = soupe d'ellipsis). Le header compte + « Ajouter un
  site » reste en tête de colonne ; les actions d'arbre (addroom/éditer/suppr)
  SONT GARDÉES (les dialogues + le panneau coexistent, pattern racks).
- **Panneau** (`props_panel` + `_site_props_card`/`_room_props_card`) : carte
  sélectionnée = nom/adresse (site) ou nom/type (salle) éditables inline,
  dirty-gated Save (admin), résumé grisé (adresse, GPS, site parent, nb baies).
  Les SÉLÉCTIONS et _refresh_sites rafraîchissent sites_table AND props_panel.
- **Splitters partagés** : mêmes classes `plan-vsplit-*` et mêmes keys
  persistées (`dcim-tree-width`/`panel-width`) que /dcim/racks — les largeurs
  suivent l'utilisateur entre les deux pages. **_PLAN_JS est installé AUSSI sur
  /dcim/sites** : ses listeners sont DÉLÉGUÉS sur document + guardés une fois
  par navigateur — sans ça, les splitters ne marchaient que si /dcim/racks
  avait été visité avant (les sélecteurs du plan ne trouvent rien → no-op).
- **Datacenter ≠ salle (kinds)** : nouvelle famille d'icônes `_DATACENTER_PIN`
  (cabine baie bleue) + `_DC_LABEL_ICON` + variante moving — l'épingle ambrée
  MAISON reste pour kind='room'. Câblée aux TROIS endroit : icône de ligne
  d'arbre, pin de carte (`_icon_for('room_dc')` — le Ctrl+clic de déplacement
  stocke le genre EFFECTIF), badge + icône du panneau. Le genre voyage comme
  `'room_dc'` dans state['moving'] (le `path` des moves reste correct :
  kind != 'site' → /dcim/rooms).
- E2E : arbre/carte/panneau sondés (layout, badge « Datacenter ») ; régressions
  tree_clicks + map_move_undo + room_protection_panel + buttons sweep PASS.

**v8.18 — Redimensionnement gauche/haut : déplacement d'origine ATOMIQUE** (bug v8.17)** :

**Le bug** (rapport utilisateur, écran incohérent + message anglais brut
« Room 'Salle A1' must be at least 18.90m wide... ») : les bords GAUCHE/HAUT du plan
déplacent l'ORIGINE de la salle — le flux était DEUX ÉTAPES (PUT la salle, PUIS
PATCH chaque baie du décalage) ; l'arbitrage 422 de v8.17 validait donc les baies
**AVANT leur décalage** → un rétrécissement légal (baie côté droit qui allait être
replacée) rejetait le PUT → l'UI montrait la preview du bord + la salle serveur
inchangée. **Fix : l'opération devient ATOMIQUE CÔTÉ SERVEUR** :
- `RoomUpdate.shift_placed_racks: bool` (flag OPÉRATIONNEL, jamais persisté —
  exclu du `model_dump(exclude_unset)` du setattr) : `update_room` décale toute
  baie placée de (nouvelle - ancienne) largeur/longueur DANS LA MÊME TRANSACTION,
  puis valide la géométrie DÉCALÉE.
- Le frontend gauche/haut envoie `{key: val, shift_placed_racks: True}` en un seul
  PUT (la boucle de PATCH par baie est SUPPRIMÉE).
- **Borne basse découverte par le test** : avec le décalage, un rétrécissement reste
  légal tant que la géométrie RELATIVE tient — la vraie limite d'un déplacement
  d'origine est la baie allant **NÉGATIVE** (avant (0,0)) : `_check_room_contains_
  racks` vérifie AUSSI x ≥ 0 / y ≥ 0 (422 « would fall before the room's origin »).
- Ce double rejet (hors bornes / négatif) reste un filet : les pre-checks client et
  le clamp du bord gardent l'UX localisée — le message brut ne doit plus jamais
  s'afficher en usage normal.
- Test : `test_room_origin_move_shifts_racks_atomically` (8→6 m avec baie à 7 m :
  200 + baie décalée à 5.0 ; 0.5 m = 422 négatif, RIEN appliqué ; sans le flag,
  rétrécissement simple = 422). **PIÈGE : il n'existe pas de route
  GET /dcim/rooms/{id}** — relire via la liste `/dcim/rooms?site_id=`.

**v8.17 — Redimensionnement de salle : UNE règle pour tous les chemins (dialog + bords + backend)** :

**Le bug** : le dialog « Modifier les dimensions » acceptait une largeur/longueur
INFÉRIEURE à l'emprise des baies placées → baies VISUELLEMENT HORS SALLE ; le drag
des bords du plan clamait correctement (mais seulement côté client). Unification
en 3 couches, même règle :
- **Helper partagé `_room_min_extent(racks, rack_models)`** (`views/dcim/common.py`) :
  (width, length) minimales pour contenir les baies placées — empreinte avec
  rotation, MÊME convention que le backend (`_check_placement`) ; les bords du
  plan CLAMPENT dessus (branches right/bottom de `_edge_resized`) et le dialog
  dims PRE-CHECK dessus (toast localisé « La salle doit contenir ses baies
  placées : au moins X m × Y m », dialog reste ouvert, AUCUN PUT).
- **Le BACKEND ARBITRE** : `update_room` appelle `_check_room_contains_racks`
  (422 nommant la baie fautive + la taille minimale) — un client périmé qui
  saute les pre-checks ne peut plus corrompre la géométrie. **RÈGLE : quand un
  geste a une contrepartie serveur, la validation backoffice est la source de
  vérité ; les pre-checks frontend sont de l'UX, jamais la garantie.**
- Test backend : `test_dcim.test_room_resize_keeps_racks_inside` (réfus 422 des
  deux axes, message nommant la baie, resize OK à la taille exacte, resize
  possible après avoir DÉPLACÉ la baie).

Environnement : cache uv complètement corrompu dans la session (archives
disparues après le purge ciblé ruff — `uv run --with playwright` importait
d'un env temporaire vide) ; `uv cache clean` complet (les venv backend/frontend
ne sont PAS dans ce cache) + re-téléchargement = autoréparation.

**v8.16 — Règle spatiale/descriptif + deux bugs UI (poignée carte, gras sélection)** :

**(1) RÈGLE : le PLAN édite le spatial (immédiat), le FORMULAIRE porte le descriptif
(Enregistrer)** — décision produit suite à l'incohérence rapportée (rotation/position
immédiates au geste mais différées au formulaire, pad du panneau sans Enregistrer).
Appliquée partout, plus AUCUNE propriété n'a deux sémantiques :
- **Panels** : rotation (baie) et dimensions (salle) retirés des formulaires — la
  rotation devient une LIGNE LECTURE-SEULE du résumé (« Face avant : 0° »), les dims
  de salle passent par un BOUTON « Modifier les dimensions » qui ouvre le dialog
  dédié (validation explicite) + les bords du plan (drag immédiat).
- **Dialog d'édition baie** : rotation retirée (x/y n'y figuraient pas).
- **Pavé de déplacement fin : DU PANEL vers l'EN-TÊTE du plan** (visible quand une
  baie est sélectionnée, admin) — un geste du plan vit avec le plan, pas dans le
  formulaire. Le toggle 10 cm/1 m l'accompagne (`test_rack_nudge` mis à jour).
**(2) Poignée de redimensionnement de la carte /dcim/sites réparée** : le JS vivait
dans un `<script>` injecté par `add_body_html` — **jamais exécuté en navigation SPA
(mi-session), LE piège v7.75 qui restait** (fonctionnait uniquement après un F5
direct sur la page). Converti en `ui.run_javascript` (garde `__dcimMapResize`).
Régression épinglée dans `test_map_move_undo` (drag de la poignée après nav SPA) —
**PIÈGE DU TEST : le rétrécissement de la carte décale l'épingle de la moitié du
delta (Leaflet recentre) → le check resize doit s'exécuter AVANT le calcul de la
position du marqueur, sinon le Ctrl+click de move rate**.
**(3) Ligne sélectionnée EN GRAS (font-weight 600)** dans les trois arbres (sites
bleu, salle orange, baie bleu) — la teinte seule manquait de lisibilité ; épinglé
dans `test_tree_clicks` (computed fontWeight == 600).
Environnement : le `uvx ruff@0.17.3` silencieusement mort (exit 1 sans sortie,
« Failed to get entrypoints ») = archive de wheel corrompue dans le cache uv —
`rm -rf ~/.cache/uv/archive-v0/<le-hash>` puis re-téléchargement.

**v8.14 — Création de baie par le BOUTON sans coords : auto-placement first-fit** :

**Le bug d'UX** : le clic droit sur le plan pré-remplit x/y (la baie atterrit sous le
curseur), le bouton « Ajouter une baie » non — la baie était créée NON PLACÉE
(invisible sur le plan, reléguée en chip). **Fix dans `_add_rack_dialog._save`**
(rack_view.py) : quand x_m ET y_m sont TOUS DEUX vides → `_auto_place(room_id,
model_id)` calcule un PREMIER EMPLACEMENT LIBRE : scan top-left → bottom-right
par pas de 10 cm, empreinte = modèle width/depth_mm (défauts 600×1000 mm,
permutée à 90/270 comme `_footprint`/le backend), les baies qui se TOUCHENT
restent légales (epsilon flottant) — le backend ne peut donc pas renvoyer 409.
Salle sans dimensions ou pleine → comportement inchangé (non placée, chips).
**Une seule coordonnée saisie** ne déclenche PAS l'auto-place (la paire
incomplète reste expliquée par la 422 « x et y ensemble ») — ne pas mettre un
`or`. E2E : `test_rack_autoplace.py` (création dialog sans coords → x/y posés,
dans les bornes de la salle, bloc VISIBLE sur le plan). Suite : 15 scénarios.

**v8.13 — Onglet Rôles : descriptions localisées (la colonne DB écrasait la locale)** :

Les libellés des 3 rôles s'affichaient en ANGLAIS dans une UI française
(« Full administration... »). **Piège classique i18n** : les clés existaient
(`roles.desc.admin/operator/user` ×3 langues) mais le rendu était
`r.get('description') or t(desc_key)` — la description STOCKÉE (seed anglais
dans la table roles) prenait le dessus sur la locale. Fix : les 3 rôles du
CATALOGUE rendent `t(desc_key)` ; seule la description brute reste pour un
rôle personnalisé inconnu. **RÈGLE : quand une clé i18n existe pour un champ,
elle PRIME sur la donnée DB (la DB ne sait pas parler 3 langues)** — vérifier
dans l'autre sens aussi : une valeur DB affichée telle quelle dans une UI
trilingue est un bug latent. E2E : `test_roles_i18n.py` (onglet Rôles, 3
descriptions françaises ET absence du libellé anglais admin). Suite E2E :
**14 scénarios**.

**v8.12 — Champs obligatoires + libellé rouge sous les champs vides (EditDialog)** :

**Le bug** : créer une baie sans choisir le modèle POSTait quand même → le
pydantic brut remontait à l'utilisateur (« L'opération a échoué [{'type':
'int_type', 'loc': ['body', 'rack_model_id'], ...}] ») — illisible.
**Le mécanisme est dans le SHELL** (components/edit_dialog.py), zéro duplication
par dialog :
- `dlg.require(*controls)` + builder `required=True` (text/number/select) : pose
  un libellé rouge (`class field-error`, « Ce champ est obligatoire », i18n
  `common.required_field` ×3 langues) DANS la dernière colonne de `field()` (le
  context manager enregistre `_field_column`, require() le ré-entre).
- **Le save est enveloppé par `footer()`** (`_validated_save`) : `validate()`
  AVANT `on_save` — champs requis vides = libellés (re)montrés + **AUCUN appel
  API** ; les dialogs n'ont RIEN à modifier, ils déclarent juste `required=True`.
- La visibilité du libellé suit `on_value_change` (remplir le champ l'efface,
  le vider le remontre) — pas seulement le clic Save.
- **« Vide » = None | chaîne blanche | collection vide** (`_is_empty`).
- Champs marqués : baie (salle+modèle+nom en création, nom en édition), site
  (nom), salle (nom), équipement (modèle+hostname). Les autres dialogs
  (passwords, IdP…) peuvent s'ajouter au fil de l'eau.
- **Pièges de test** : (1) le bouton Save est DIRTY-GATED — un formulaire
  vierge ne peut PAS être soumis (le clic ne fait rien) : le scénario réel du
  bug = nom rempli + modèle absent ; (2) le PREMIER input vide d'un dialog est
  l'input INTERNE d'un q-select — cibler le champ par son `.field-label`
  (`lbl.nextElementSibling.querySelector('input')`, pattern de test_racks_undo) ;
  (3) `offsetParent` est peu fiable dans un dialog position:fixed — sonder la
  visibilité par `getComputedStyle(e).display !== 'none'` + `height > 0`.
- E2E : `test_dialog_required.py` (6 checks : dialog reste ouvert, libellé
  rouge exactement sur le modèle manquant, texte localisé, AUCUNE création,
  libellés s'effacent une fois remplis, re-vide le nom le remonte).
- **Généralisation à TOUS les dialogs du shell** (champs marqués d'après ce que
  le BACKEND exige réellement, sinon le libellé rouge n'est que du cosmétique) :
  modèle baie/équipement (brand+model_name+u_size/height_u — les nombres
  protègent AUSSI des `int(None)` des payloads), clone de modèle (model_name),
  IdP création (name+issuer+client_id+**secret**) et édition (sans le secret :
  vide = inchangé), coffre (nom toujours, le SECRET UNIQUEMENT à la création —
  une édition au champ vide = « conserver », dlg.require(pw) si `entry is None`
  seulement), dialog dims salle (largeur+longueur : vider = repousser le plan),
  élévation 2FA et disable 2FA (le code avant tout appel API).
  **Fix associé dans `_e2e.run()`** : les scénarios à signature `test(page,
  errors)` (test_buttons collecte lui-même les page errors) reçoivent
  `(page, errors)` — introspection de la signature (le crash v8.12 :
  « test() missing 1 required positional argument »).
- **/settings couvert** : le dialog CREATE USER est MIGRÉ sur le shell EditDialog
  (username `required=True`, hint de rôle dynamique préservé, boîte d'info +
  toast du mot de passe à usage unique inchangés) — il était en pattern brut
  avec un toast warning manuel. **Dialogs /settings non marqués et pourquoi** :
  change-role (le select est prérempli de l'utilisateur, jamais vide), jobs
  (type select avec défaut ; cron/params = sémantique de DIFF, un champ vide
  signifie « sans changement » ; le JSON est déjà validé localement par toast),
  détails de job (lecture seule). `dialog_anchor` n'existe que côté DCIM : le
  shell retombe sur nullcontext — sûr tant que le dialog est créé HORS
  refreshable (cas du bouton create user, au-dessus de la table).
  **Pièges E2E /settings** : onglets LAZY (le corps ne se construit qu'à la
  PREMIÈRE activation — attendre après le clic d'onglet), libellés localisés
  (« Utilisateurs & rôles », « Créer un utilisateur »), et le RESULT: PASS d'un
  probe maison avec finally+finish s'imprime AVANT le traceback — codes de
  retour, pas la ligne RESULT.

**v8.11 — Déplacement fin d'une baie : flèches clavier + pavé virtuel + Ctrl+Z coalescé** :

Quand une baie est sélectionnée sur le plan /dcim/racks (ou dans l'arbre), les
**FLÈCHES** la déplacent de **10 cm** ; **Maj+flèches = 1 m** (admin only —
ui.keyboard ignore les inputs, les champs du panneau ne nudgent jamais).
- **Chemin partagé** : `_nudge_selected` → `_nudge` → `_apply_rack_move`
  (clamp + PATCH + refresh) — le backend arbitre toujours les chevauchements
  (409/422) ; `_room_racks()` = `_fetch` NU (pas le cache) : les flèches
  successives partent de la DERNIÈRE position re-fetchée, pas d'un dict périmé.
- **Piège SNAP** : le magnétisme de 25 cm du drag aurait AVALÉ un pas de 10 cm
  près d'un bord aligné (une baie au mur ne pouvait jamais s'en écarter au
  clavier). `_snap` accepte désormais un `snap_m` ; le nudge passe **0.05** :
  micro-alignement préservé, pas fin jamais happé.
- **Ctrl+Z COALESCÉ** : `_apply_rack_move` gagne `push_undo`/`moved_toast` ;
  les flèches consécutives d'une MÊME baie poussent UNE entrée d'undo (la
  première de la série capture l'avant-position) — toute AUTRE geste (drag,
  drop de chip, rotation, Undo) CASSE la streak via `state['rack_nudge_streak']`
  posé à None dans ces trois chemins. Pas de toast au nudge (le bloc qui bouge
  sur le plan EST le feedback ; le key-repeat en ferait une pluie).
- **Pavé virtuel** (tablettes) : croix de 4 boutons dans le panneau de
  propriétés de la baie (admin), libellé « Déplacement fin » + hint 10 cm /
  Maj = 1 m / Ctrl+Z série entière.
- E2E : `test_rack_nudge.py` (création API à x/y connus, VRAIES frappes
  flèches : 3×droite = +0.3, Maj+bas = 1 m, Ctrl+Z UNIQUE restaure la
  position d'avant-série, bouton du pavé = -0.1). Régressions racks 5/5
  (dot, racks_undo, delete_undo, delete_blocked, tree_clicks) exit 0.
- **Compléments suite au retour utilisateur** : (1) **preventDefault** — les
  flèches faisaient aussi DÉFILER la sous-page / bouger le caret : listener
  keydown CAPTURE dans `_PLAN_JS` qui preventDefault les ArrowKeys
  UNIQUEMENT si un bloc `.room-plan-sel.room-plan-admin` existe (nouv. classe
  posée sur le bloc sélectionné quand admin — une clique sans sélection ou un
  profil non-admin garde le scroll natif) et JAMAIS quand la cible est un
  input/textarea ; (2) **pas du pavé** : un clic de bouton ne transporte PAS
  les modificateurs clavier → toggle explicite « 10 cm | 1 m »
  (`state['nudge_pad_step']`, survit au re-render du panneau) ; au clavier
  c'est MAJ (pas Ctrl) qui fait 1 m ; (3) **`test_racks_undo` rendu
  idempotent** : son dernier check laissait volontairement un `zz-undo-del`
  recréé sans jamais nettoyer → les runs suivants cliquaient la MAUVAISE
  ligne et comptaient avec un résidu (3 orphelins retrouvés en base dev,
  purgés) ; ` _cleanup(tok)` au début ET en finally.

**v8.10 — SSE live sur /passwords (+ bug : notify APRÈS commit = jamais livré)** :

Le pattern signal s'applique enfin au coffre (la question était restée ouverte depuis
v8.7) :
- **Backend** : `vault_changed {user_id}` émis à la création, l'édition ET la
  suppression — **TOUJOURS DANS la transaction, avant le commit**
  (`notify_event` = pg_notify livré AU COMMIT). **BUG découvert** : le delete
  l'émettait APRÈS son commit → transaction séparée jamais committée → le
  pg_notify n'était JAMAIS livré sur Postgres (invisible : aucun handler
  n'existait). **Règle : notify_event APRÈS commit = événement fantôme.**
- **events_client** : handler `vault_changed` qui bump `vault_refresh_counter`
  **SEULEMENT si `evt.user_id == storage.user_id`** (le coffre est personnel ;
  l'événement est broadcasté à tous les abonnés, le filtre est côté CLIENT) ;
  compteur ajouté à la liste `_resync`.
- **passwords_content** : watcher `debug_timer(0.5, ..., 'pw-sse')` page-scopé →
  `table.refresh()`. Un double rafraîchissement local (action + SSE) est
  bénin (fetch idempotent). Le dialog reveal vit HORS du refreshable → un
  SSE pendant un reveal ne le ferme pas.
- **REVEAL n'émet rien** (une lecture ne reconstruit pas la table) — épinglé
  dans `test_sse_propagation.test_vault_mutations_reach_owner_tabs` (create/
  edit/delete portent user_id=1, reveal → queue vide) + check E2E
  « API-created entry appears live (SSE) » dans test_passwords.

**v8.9 — Fix Makefile seed-dcim : le `$` simple happé par make** :

Le target `seed-dcim` portait `${SEED_PASSWORD:?...}` (SINGLE `$`) alors que tous les
autres gardes du Makefile (`perf`, `test-sse-ui`, `test-identity-ui`) utilisent
`$${VAR:?...}` (DOUBLE `$`). **En recipe, make EXPANSE d'abord** : `${SEED_PASSWORD:?msg}`
est lu comme une référence de substitution sans `=` → make cherche une variable
NOMMÉE « SEED_PASSWORD:?msg » → undefined → VIDE ; le shell ne voit JAMAIS le garde
`:?` (syntaxe shell) et le script python reçoit SEED_PASSWORD vide → « SEED_PASSWORD
required » exit 2. Le target était donc cassé pour TOUTE invocation
`SEED_PASSWORD=x make seed-dcim` (jamais remarqué : seedée une fois, puis plus
jamais rejouée en direct). **Règle : dans une recipe make, tout `$` destiné au
SHELL = `$$`** (cf. les `$$t` des boucles test-e2e). Fix + répétition CI locale
complète (stack fraîche -p infra-ci → make seed-dcim → smoke 3/3 exit 0).

**v8.8 — CI Gitea e2e : seed DCIM + langue française de session + harnais anti-faux-vert** :

- **Le job e2e sème le dataset DCIM** (`SEED_PASSWORD=... SEED_BASE=... make
  seed-dcim`) :
  les scénarios ciblent « Salle A1 » et les catalogues — une base fraîche n'a RIEN
  (bootstrap ne sème que l'admin). **Le seed donne désormais des DIMENSIONS à
  Salle A1 (8×12 m)** : le plan 2D ne se rend que pour une salle dimensionnée, et
  `POST /dcim/racks` avec x_m/y_m répond 422 sinon — sur la base de dev de
  Nicolas, les dims avaient été posées à la main après coup.
- **Langue de session E2E** : la suite ENTIERE suppose l'UI FRANÇAISE (toasts,
  dialogs, statuts localisés du tooltip baie) ; or la langue vit dans
  `app.storage.user['language']` avec **défaut 'en'** — un profil navigateur
  vierge (CI) démarre ANGLAIS. `open_admin` passe donc par la vraie page
  /account APRÈS le login et bascule le select Langue sur « Français » si la
  valeur affichée n'y est pas déjà (le profil local de Nicolas l'a → skip, zéro
  bruit d'audit).
- **Harnais anti-faux-vert** (leçon de v8.6) : « RESULT: PASS » provenait de
  `finish()` appelé dans un `finally` — imprimé AVANT la propagation du
  traceback, un crash se lisait comme un PASS dans tout grep. (1) `_e2e.run()`
  durci : exception → traceback d'abord, verdict FAIL, exit non-zéro. (2) Les
  12 scénarios migrent sur `run(test)` (plus de blocs `__main__` maison).
  **RÈGLE : le verdict d'un scénario = son CODE DE RETOUR, jamais la ligne
  RESULT seule.**
- Répéter un job CI en local : projet compose séparé `-p infra-ci` + ports CI
  (18080/18000), seed, puis scénarios avec E2E_BASE/E2E_API — smoke 3/3 +
  test_passwords PASS **avec codes de retour vérifiés** sur la stack fraîche.

**v8.7 — Coffre : lien tenant optionnel sur les entrées de mots de passe** :

Certain entrées du coffre vivent dans le monde d'un TENANT (client), pas seulement
dans celui de l'utilisateur — une entrée peut maintenant porter `tenant_id`.
**Pattern forward-looking identique à `racks.owner_tenant_id`** : entier indexé
SANS FK (la table `tenants` n'existe qu'en phase D ; révision idempotente
`0011_password_tenant`).
- **DTOs** : `tenant_id` sur PasswordCreate/Update/Out. **Sémantique de l'édition
  = PRÉSENCE DE CLÉ** (pas l'habituel ignore-null du fichier) : envoyer la clé
  re-lie l'entrée, `null` la DÉLIE, omettre la clé ne touche à rien — implémenté
  via `body.model_fields_set` (pydantic v2). Le frontend envoie donc la clé à
  CHAQUE save (créer et éditer) : vider le champ délie l'entrée.
- **API** : `GET /passwords?tenant_id=N` filtre par tenant (une entrée personnelle
  ne matche JAMAIS un filtre tenant) ; la vie privée du coffre ne change pas —
  le lien est une simple métadonnée par utilisateur, PAS un partage inter-users.
- **Frontend** : champ « Tenant » (ui.number, min=1, hint) dans la dialog
  création/édition (inclus dans le `track()` dirty) + colonne TENANT dans la
  table. **Aujourd'hui l'id est nu** (pas de table tenants) ; quand la phase D
  existera, le champ deviendra un select de tenants et la colonne leur nom.
- Tests : `test_passwords.test_tenant_link_and_filter` (création portée, filtre,
  keep/clear par présence de clé, réponse du filtre vide après déliaison).

**v8.6 — CI Gitea e2e : ports CI décalés + détection d'hôte + must_change_password** :

Trois blocages réels du premier run e2e (tous reproduits/résolus sur une stack de
répétition locale `-p infra-ci`) :

- **`localhost` du job ≠ hôte** : le job act_runner vit dans SON conteneur ; les
  ports publiés par compose vivent sur l'HÔTE. **`compose.ci.yaml`** (override
  `COMPOSE_FILE=docker-compose.yaml:compose.ci.yaml`) publie backend ET frontend
  sur **0.0.0.0 ports décalés 18000/18000→18080** (le 127.0.0.1:8000 de prod est
  volontairement loopback-only = injoignable du job ; les ports décalés évitent
  le conflit avec une stack de dev qui tournerait sur le même hôte runner).
  **`!override` exige compose ≥ 2.24** (sans le tag, compose MERGE les listes de
  ports → double publication). Le job détecte l'hôte joignable : localhost
  (exécuteur host) puis **la passerelle par défaut** (`ip route`) — les ports
  0.0.0.0 de l'hôte écoutent sur le pont réseau du job → docker executor OK sans
  network_mode: host ; exporte `E2E_BASE`/`E2E_API` (vars lues par
  `scripts/e2e/_e2e.py`).
- **`must_change_password` du seed** : une base FRAÎCHE sème l'admin avec le
  flag à True → le login E2E atterrit sur le DIALOG de changement de mot de
  passe, jamais sur `.page-title` (invisible en local : l'admin de dev a déjà
  changé son mot de passe). Le job le lève une fois par API :
  login → **`PUT /me/password`** (⚠ SANS préfixe /users — le router users n'a
  PAS de prefix) avec `{new_password}` = même mot de passe (204 → flag levé).
- **Répétition locale d'un job CI** : `docker compose -p infra-ci` (projet
  séparé = conteneurs/volumes séparés, la stack de dev n'est pas touchée) +
  `E2E_BASE=http://localhost:18080 E2E_API=http://localhost:18000` — le smoke
  3/3 PASS sur une base fraîche avec cette séquence. **JAMAIS de `down -v` sur
  le projet par défaut** (volumes = données de prod de l'utilisateur).

**v8.5 — Sites tree : bouton « ajouter une salle » à la taille des autres + table responsive** :

- **Taille du picto du bouton addroom** : il portait `_ROOM_LABEL_ICON` (14×14,
  taillé pour les LIBELLÉS) contre des icônes Material 24px rendues pour
  éditer/supprimer → bouton nain. **`_ROOM_BUTTON_ICON`** (dcim_assets, même
  derivation par remplacement width/height) en 24×24 = hauteur rendue EXACTE
  d'une icône Material dans le même q-btn dense round (mesuré 24/24, bouton
  33.6px pour tous).
- **Responsive de la table sites** : `table-layout: fixed` (règles dans
  `_DCIM_TABLE_STYLE` — inline par page, immunisées au cache SW) + classe
  `.dcim-sites-tree` passée à `tree_table(css_classes=...)`. **Toutes les
  colonnes ont un `headerStyle: width: %` SAUF ADRESSE** — en layout fixed la
  colonne sans largeur est l'ÉLASTIQUE : elle absorbe tout le rétrécissement
  de la fenêtre et ses cellules tronquent en ellipsis (td en
  nowrap/overflow-hidden/text-overflow). Auparavant l'adresse (245 caractères
  constatés) forçait un débordement horizontal de toute la table.
  **Slot `body-cell-address`** (`_SITES_ADDRESS_SLOT`, sites.py) : le q-tooltip
  au survol porte l'adresse COMPLÈTE — rien n'est perdu derrière les « ... ».
  Régression E2E dans `test_tree_clicks` : taille du picto = taille de l'icône
  éditer (±2px) + `scrollWidth - clientWidth == 0` sur `.dcim-sites-tree`.
  **NOTE** : un mouseover synthétique ne déclenche PAS les q-tooltips Quasar —
  en E2E, toujours `locator.hover()` réel.

**v8.4 — CI Gitea : premier run réel, setup-uv éjecté, ruff configuré + épinglé** :

- **`astral-sh/setup-uv@v4` échouait sur l'act_runner** (exitcode 1, avant toute
  commande du projet) : action Node tierce qui interroge l'API GitHub pour la
  dernière release d'uv — fragile sur runner auto-hébergé. **Remplacée par le
  programme d'installation officiel dans une étape `run`** :
  `curl -LsSf https://astral.sh/uv/install.sh | sh` +
  `$HOME/.local/bin >> $GITHUB_PATH`. Les étapes utilisent alors
  `uv run --no-project --python 3.12 -- python ...` (uv provisionne Python
  lui-même, plus d'étape « Install Python »).
- **Le gate ruff n'avait JAMAIS réellement tourné** (le workflow GitHub
  n'a jamais exécuté) : ruff 0.17 a ÉLARGI ses défauts (import sorting,
  PLR, UP, RUF...) → 97 erreurs. Décision : **config `[tool.ruff.lint]`
  dans backend/pyproject.toml, `select = ["E4","E7","E9","F"]`** (le vrai
  breakage : noms non définis, imports/variables inutilisés, syntaxe) ;
  les familles de style resteront une décision séparée, pas un gate que
  le code n'a jamais passé. Les 13 violations réelles sont corrigées
  (imports morts, f-strings vides, 2 F841 corrigés À LA MAIN en
  conservant les appels `await` — les fixes « unsafe » de ruff auraient
  supprimé des appels aux effets réels : `stream.__anext__()` consomme la
  trame). **Ruff ÉPINGLÉ dans le workflow et `make check` :
  `uvx ruff@0.17.3`** — une future version pourrait encore élargir les
  défauts et rougir le gate du jour au lendemain ; bumper est un acte
  délibéré. `make check` inclut désormais ruff (parité local/CI).

**v8.3 — Fix halo orange orphelin après déplacement de salle (NameError de portée)** :

**Symptôme** : après un Ctrl+clic-dépôt de salle sur la carte /dcim/sites, l'épingle
arrive à la nouvelle position mais le ROND ORANGE POINTILLÉ reste à l'ancienne.
**Cause racine (prouvée dans les logs, pas devinée)** : `_redraw_halo` était défini
DANS la portée imbriquée de `sites_map()` (le refreshable), alors que
`_redraw_map_layers()` (portée `sites_tab`) l'appelait en dernière ligne →
`NameError: '_redraw_halo' is not defined` APRÈS le redraw des clusters (les
épingles bougent, le halo jamais) — et `safe_auto_refresh` AVALAIT l'exception
(une ligne ERROR « nicegui » dans les logs, rien à l'écran). **Diagnostic** :
`docker compose logs frontend | grep NameError` — la traceback pointait
sites.py:612. **Fix** : la fonction est remontée à la portée `sites_tab` (avant
`_redraw_map_layers`) ; le moveend de la carte l'utilise par closure — elle ne
doit PLUS être redéfinie dans `sites_map`. **Régression E2E** :
`test_map_move_undo` vérifie maintenant que l'anneau (path SVG pointillé
`stroke="#f59e0b"` de l'overlay pane) est à <60 px de l'épingle, AVANT le move
et APRÈS le dépôt. **Pattern général** : quand un rafraîchissement « marche à
moitié » (une partie de l'UI bouge, une autre reste figée), chercher d'abord une
exception avalée — les timers SSE/poll passent par `safe_auto_refresh` qui log
sans casser la page.

**v8.2 — Tooltip baies dans l'arbre + suppression de la colonne racks.position** :

- **Tooltip de ligne baie** (arbre /dcim/racks) : convention générique **`tip`**
  dans `tree_table.py` — `<q-tooltip v-if="props.row.tip">` sur le div de ligne
  (n'importe quelle row peut en porter un). Les rows baie construisent le texte
  via `dcim.rack.tip.empty` / `dcim.rack.tip.count` (fr : « Baie {name} de type
  {status} — vide / {n} élément(s) »), statuts localisés par les clés
  `dcim.rack.status.{active|reserved|decommissioned|zrr}` ; le comptage vient du
  `dev_counts` déjà calculé pour le point d'occupation. **PIÈGE format** :
  `.format(n=...)` en DEUX appels sur un gabarit à plusieurs placeholders lève
  `KeyError` au premier (tous les placeholders sont résolus à CHAQUE appel) —
  un SEUL `.format(n=..., name=..., status=...)`. E2E : check de tooltip dans
  `test_tree_clicks` (hover du nom + lecture du `.q-tooltip:visible`, le statut
  est le LABEL FR, pas la valeur brute).
- **Colonne `racks.position` SUPPRIMÉE** (révision idempotente
  `0010_drop_rack_position`, pattern 0006) : c'était un libellé texte libre
  « allée/rangée » jamais rempli — redondant avec le nom et le plan 2D.
  **NE PAS CONFONDRE avec `x_m`/`y_m`/`rotation`** (position sur le plan de
  salle, conservés) ni `devices.rack_position_start` (U dans la baie, conservé).
  Retirée des DTOs RackCreate/Update/Out, du modèle, du panneau de propriétés,
  des dialogs d'édition/création baie, du seed ; clé i18n `dcim.col.position`
  supprimée. Un client périmé qui envoie `position` est IGNORÉ silencieusement
  (pydantic ignore l'extra, pas de 422 — testé dans test_dcim.py).

**v8.1 — CI E2E sur Gitea Actions + gates locaux (étape 2 de TO_DO.order)** :

**Le projet vit sur un Gitea privé, PAS sur GitHub.** La CI utilise **Gitea Actions**
(syntaxe GitHub-compatible) : workflow canonique dans **`.gitea/workflows/`** —
l'ancien `.github/workflows/ci.yml` est SUPPRIMÉ (Gitea lit AUSSI `.github/workflows/`
→ le garder aurait joué chaque pipeline deux fois).

- **Workflow `ci.yml`, 2 jobs** : `quality` (compileall + i18n + ruff + pytest, sans
  Docker) à chaque push/PR ; `e2e` (job séparé) : génère un `.env` de CI **avec des
  secrets forts aléatoires** (le fail-fast les exige — `openssl rand -hex 32`,
  SEED_ADMIN_PASSWORD généré, VAULT_MASTER_KEY `head -c 32 /dev/urandom | base64`),
  `make up-core` (compose SANS Keycloak, `--wait` sur les healthchecks), Playwright
  `install chromium --with-deps`, puis `make test-e2e-smoke`. Suite COMPLÈTE
  (~30 min) via *Run workflow* avec input `full=true`.
- **⚠ PRÉREQUIS act_runner** (consignés en tête du workflow) : le job doit avoir
  `docker` + plugin compose v2, ET un RÉSEAU PARTAGÉ avec la stack qu'il démarre
  (les tests joignent localhost:8080 / 127.0.0.1:8000 — exécuteur host ou docker
  executor avec `network_mode: host`). C'est LE point à vérifier sur le runner
  de Nicolas avant de croire un échec « c'est la CI ».
- **Cibles Makefile (locales = CI, mêmes commandes)** : `test-e2e-smoke`
  (3 scénarios critiques `test_rack_dot test_tree_clicks test_rack_delete_blocked`,
  liste pilotable par `E2E_SMOKE=`), `gate` (check + smoke), `gate-full`
  (check + 12 scénarios), `up-core` (compose sans profile keycloak + `--wait`).
- **Hook pre-push OPTIONNEL** : `make install-hooks` → `git config core.hooksPath
  .githooks` ; `.githooks/pre-push` lance `make check` (~1 min). Jamais installé
  silencieusement ; contournable `git push --no-verify` ; retrait :
  `git config --unset core.hooksPath`.
- **Fix `make help`** : le regex awk excluait les CHIFFRES — tout target avec un
  chiffre (`test-e2e`, `test-e2e-smoke`) était invisible dans le help depuis sa
  création. Regex : `^[a-zA-Z0-9_-]+:.*?## `.

**v8.0 — Secrets réels + fail-fast placeholders + passe perf n° 1 (étapes 0-1 de TO_DO.order)** :

**(1) SECRETS** : le `.env` de prod tournait avec le **JWT_SECRET placeholder du README** — le fail-fast ne l'attrapait pas (>32 caractères). Corrigé : secrets réels générés (JWT_SECRET, STORAGE_SECRET, **VAULT_MASTER_KEY dédié** — nouveau, passé par compose), les placeholders README ajoutés à `_WEAK_SECRETS` (test dédié), **`scripts/rotate_vault_key.py` = la procédure de rotation du coffre** (copié dans le conteneur, `OLD_JWT_SECRET`/`OLD_VAULT_MASTER_KEY` en env, déchiffre avec l'ancienne clé + rechiffre avec la config courante ; entrées indéchiffrables listées et épargnées). **PIÈGE tests : `test_secrets._validate` écrit `SEED_ADMIN_PASSWORD` via `os.environ` SANS monkeypatch — le fixture doit snapshotter/restaurer JWT_SECRET et SEED_ADMIN_PASSWORD, sinon la valeur du dernier test FUITE dans tous les fichiers suivants et casse leurs logins admin/admin (trouvé parce que le nouveau test laissait un mot de passe fort en héritage).** ⚠ La rotation de JWT_SECRET/STORAGE_SECRET déconnecte tous les navigateurs (attendu).

**(2) PASSE PERF n° 1** (mesures avant/après : **143 → 53 appels REST pour la même sonde**, ~5 appels/page au lieu de 10-12, budget poll sans changement : 0) :
- **`_fetch_cached(cache, path, params)`** (dcim/common.py) : déduplication par cycle — même (path, params) dans le TTL (5 s) et l'ÉPOCH courante = UNE requête fil, quel que soit le nombre de refreshables. **L'epoch (module-level, un par process) est bumpée par (a) toute écriture réussie (`_call`/`_write`) et (b) tout signal SSE entrant (`_watch_sse` voit le compteur bouger)** — SANS le (b), un changement venu d'un AUTRE navigateur était servi depuis le TTL et raté indéfinissement (le poll est désarmé quand le SSE est sain) : l'invalidation par signal SSE est ce qui rend le cache CORRECT, pas optionnel. **Les pré-checks destructifs (garde 409 avant delete) restent sur `_fetch` NU** — un « vide » périmé autoriserait une suppression.
- **`_load_cache` paresseux par page** (`_PAGE_CACHE_KEYS`) : models ne charge plus sites/rooms, devices plus de rack-models, etc. **Conséquence : `rack_view` (partagé overview/racks) ne doit PLUS lire `cache['device_models']/['rack_models']` — il self-fetche via `_fetch_cached`** (idem `_add_rack_dialog` pour rooms/rack-models). Toute section réutilisée depuis plusieurs pages doit self-fetcher ses listes.
- **Backoff du poll 30 s** : `_poll_refresh` ne refetch QUE si `sse_status.connected` est faux (le watchdog 25 s flippe le statut → le poll reprend ; le fallback survit). 
- **Clé du coffre en cache** (vault.py) : PBKDF2 200k (~27 ms) dérivé UNE FOIS par process (fingerprint = VAULT_MASTER_KEY|jwt_secret) — le KDF protège du brute-force HORS-LIGNE d'un dump, pas du process qui détient déjà le secret.

**v7.99 — Régression de l'unification des arbres : clics de lignes morts + picto salle sur « ajouter une salle »** :

**(1) LA cause racine : `@click.stop` conditionnel**. Le slot unifié posait `@click.stop="row.chevron === 'after' && $emit('toggle', ...)"` sur le div de CHAQUE ligne — **le modificateur `.stop` de Vue appelle `stopPropagation()` INCONDITIONNELLEMENT, même quand l'expression est fausse** : le clic ne remontait jamais au `<tr>`, `rowClick` ne tirait jamais → sélection morte dans l'arbre baies (salles/baies « ne produisent rien ») ET dans l'arbre sites. **Pourquoi les tests E2E n'ont rien vu : les dispatchs synthétiques sur le `<tr>` contournent les divs internes (l'événement part DU tr, les handlers des descendants ne sont pas dans le chemin)** — seule une vraie souris qui clique le TEXTE de la ligne prend le chemin réel. Fix : **plus AUCUN @click sur le div de ligne** (le template unifié ne fait que rendre) ; le pliage au clic de ligne (sites de l'arbre racks, `chevron: 'after'`) vit désormais dans le HANDLER rowClick de la page (`_tree_click` → branche kind='site' → toggle), le curseur main via `row_class: 'cursor-pointer'`. **RÈGLE : jamais de `.stop` conditionnel dans un slot ; le stop se décide par TEMPLATE SÉPARÉ ou côté handler Python.**

**(2) Picto salle sur « ajouter une salle »** : `_act()` gagne un paramètre `html` (SVG inline) et `_TREE_ACTIONS_SLOT` rend `<span v-html="btn.html">` QUAND il est présent, `<q-icon :name>` sinon — le bouton addroom des lignes sites porte le picto maison ambre des salles (cohérence avec la carte et les lignes).

**(3) `scripts/e2e/test_tree_clicks.py` (vrai clic)** : 9 vérifications — sélection site (clic/dé-clic), sélection salle, présence du picto SVG sur le bouton addroom, pliage/dépliage de branche au clic de ligne site (arbre racks), apparition du plan au clic d'une salle, sélection + panneau au clic d'une baie. **Les clics sont des vrais `locator.click()` sur le SPAN du nom (le chemin souris réel)** — c'est le seul moyen d'attraper les régressions de propagation ; un dispatch sur le tr les masque.

**v7.98 — Bug coffre « modifier un mot de passe » (x2) + balayage de boutons (test_buttons)** :

**(1) Les DEUX bugs du dialog d'édition du coffre** : (a) `pw.set_placeholder(...)` — **`Input` n'a pas de set_placeholder** : le placeholder est un argument de CONSTRUCTEUR — le handler levait une AttributeError côté serveur (silencieuse pour l'utilisateur : le dialog ne s'ouvrait juste jamais) ; (b) l'édition envoyait `password: ''` (champ volontairement vide = « inchangé ») → **422** `String should have at least 1 character` — le garde `if pw.value:` du payload n'avait jamais atterri (le script qui devait l'écrire avait planté sur une erreur de citation AVANT le write). Fix : placeholder au constructeur (`placeholder=t('pw.keep') if entry else None`) + n'envoyer `password` que si le champ est rempli. **RÈGLE : un garde documenté en commentaire doit se VOIR dans le code — vérifier après chaque « fix » que la ligne existe bien dans le fichier.**

**(2) `scripts/e2e/test_buttons.py` — balayage de TOUS les boutons** : phase A, sur chaque page (les 6 onglets de /settings inclus), chaque bouton du CORPS DE PAGE (hors header/drawer, couverts par les tests de navigation) est cliqué : aucune pageerror JS, tout dialog/menu ouvert doit se refermer avec Échap (un dialog bloqué = un bug). **Les actions IMMÉDIATES sur données réelles sont EXCLUES du balayage aveugle** (reset password, activer/désactiver user, toggle IdP, kick session, suppression de photo) par tooltip/icône et testées en phase B sur des lignes JETABLES créées par le test (user, IdP, entrée coffre). Phase C : `docker compose logs frontend` ne doit montrer AUCUN Traceback frais après le balayage (bruit Drawer filtré). **PIÈGES découverts** : (a) **le /settings entier est en LIGNES DIV (`px-4 py-3`), pas des Quasar tables** — users, sessions, IdP : `tbody tr` ne matche RIEN ; l'ancre de ligne fiable est `div[class*="px-4"][class*="py-3"]` ; (b) **les onglets settings sont LAZY + construits UNE FOIS** : une ligne créée après le premier rendu n'apparaît PAS — naviguer away/back (rebuild de la sous-page) avant de chercher la ligne ; (c) **un walk d'ancêtres non borné attrape la PREMIÈRE ligne** — lors du test du toggle IdP jetable, le balayage a basculé le VRAI IdP « keycloak Dev » (restauré immédiatement via l'API + audit vérifié) : TOUJOURS ancrer le sélecteur sur le conteneur de la ligne visée ; (d) `swap_horiz` (changement de rôle) ouvre un DIALOG (annulable) — sans danger dans un balayage, MAIS l'audit reste l'arbitre : vérifier les actions sensibles dans `audit_log` après tout test d'interface ; (e) il n'y a PAS de bouton d'édition sur une ligne user (le dialog existant est le changement de rôle) ; (f) Playwright `page.evaluate` passe UN SEUL argument : destructurer `(args) => { const [a, b] = args; ... }`.

**v7.97 — Découpage dcim_content étape 2 (package views/dcim/) + unification des treeviews** :

**(1) Le monolithe est découpé** : `dcim_content.py` (3 573 l.) devient l'ORCHESTRATEUR (403 l. : state/cache/refreshers, ancre de dialogs, helpers partagés en closures, vue overview, dispatch) et les sections vivent dans **`views/dcim/`** : `common.py` (helpers API/UI module-level : `_fetch/_call/_write/_api_error_toast/_badge/_owner_cell/_act/_is_admin/_site_coords/POLL_SECONDS/_SECTION_TITLES` — LE point d'import unique), `sites.py` (1 148 l.), `racks.py` (1 202 l.), `rack_view.py` (425 l. : vue de baie + dialogs baie), `devices.py`, `models.py`. **Technique d'extraction : INJECTION DE DÉPENDANCES par paramètres** — `symtable` donne les variables libres EXACTES de chaque section, la fonction extraite prend ces noms comme PARAMÈTRES (mêmes noms = corps du texte INCHANGÉ, zéro renommage) : `sites_tab(_delete_room_flow, _dialog_scope, admin, cache, refreshers, state)`, `racks_tab(_add_rack_dialog, _delete_guarded_flow, _delete_room_flow, _rack_visual, _site_label, admin, cache, refreshers, state)`, `devices_tab(_attachments_dialog, _dialog_scope, admin, cache, refreshers, state)`, `models_tab(_dialog_scope, admin, cache, refreshers)`, `rack_visual(_dialog_scope, _rack_dialog, admin, cache, rack)`. Les fonctions INTRA-groupe (site/room dialogs dans sites, _rack_dialog dans rack_view) migrent ENSEMBLE et se référencent en module. L'orchestrateur lie les helpers à dependencies externes via `functools.partial` APRÈS la définition de `_site_label` (`_rack_visual`, `_add_rack_partial` — les dicts mutent EN PLACE, les partials restent valides toute la page). **PIÈGES** : (a) un module copié du header de dcim_content emporte SA docstring d'origine → `from __future__` n'est plus en tête → SyntaxError : retirer le bloc docstring dupliqué ; (b) les imports implicites (cf. piège math v7.96) ; (c) `main.py` appelle toujours `dcim_content.content` — l'orchestrateur EST dcim_content.py (pas de renommage de route). **Validation : suite E2E 10/10 AVANT l'unification** (chaque test cible une section — un échec pointe directement le module fautif).

**(2) Treeviews UNIFIÉS** : **`components/tree_table.py`** — UN template de slot de nom générique + `tree_table(rows, columns, handlers)` (pagination=0, row_key='uid' forcés). Les deux arbres partagent maintenant les CONVENTIONS DE ROW explicites : `indent` (px), `flag` (classe du flag caché — peint si `selected`, le CSS `tr:has(td .flag)` est INCHANGÉ), `icon_html` (SVG v-html) **ou** `picto {bg,border}` + `dot` (picto statut baie + point vert d'occupation), `has_children`/`expanded`, **`chevron` : 'before' (l'icône plie, sites) | 'after' (toute la LIGNE plie au clic, chevron décoratif en fin — sites de l'arbre racks) | '' (feuille)**, `name_class`. Le toggle émet TOUJOURS `toggle` avec la row ; la sélection (rowClick), le binding carte/plan et l'état de pliage restent À LA PAGE. **Les flags de sélection ont DÉMÉNAGÉ du slot d'actions (sites) vers le slot de nom** — le CSS cible `td .flag` indifféremment à la position ; `_TREE_ACTIONS_SLOT` ne rend plus que les boutons. **Supprimé : `_TREE_NAME_SLOT` et `_RACKS_TREE_NAME_SLOT`** (dcim_assets) + leurs imports partout. **Piège de template : les slots Vue sont insensibles au whitespace mais l'indent des ROWS (indent/px) est une donnée — 24 px par niveau (racks), 30 px fixes (rooms sites), 66 px (baies) ; la duplication du flag room-sel-flag de l'ancien slot racks a disparu avec lui.**

**v7.96 — QR TOTP, 2FA dans la carte Sécurité, coffre de mots de passe, découpage dcim_content** :

**(1) QR code TOTP** : le dialog setup de /account affiche un QR SCANNABLE de l'URI otpauth (lib `qrcode` côté FRONTEND, rendu SVG inline — `qrcode.image.svg.SvgPathImage`, PAS de PNG/Pillow ; le SVG fait 33 mm par défaut → remplacer width/height par du px), fond blanc (les QR sur fond sombre ne scannent pas). La section 2FA vit désormais DANS la carte Sécurité de /account (divider + card-title, plus de carte imbriquée).

**(2) Coffre de mots de passe (Password vault, nav « Mots de passe » remplaçant Démo 1)** : stockage personnel chiffré au repos — **`app/core/vault.py` : Fernet (AES-CBC+HMAC, IV frais à chaque sauvegarde — deux mots de passe identiques n'ont jamais le même ciphertext) ; la clé MAÎTRE vient de `VAULT_MASTER_KEY` (base64 32 octets) ou est DÉRIVÉE de JWT_SECRET (PBKDF2 200k, sel fixe) — ELLE NE VIT JAMAIS DANS LA BASE : un dump complet ne décrypte rien**. Table `password_entries` (révision idempotente `0009`), endpoints `/passwords` (GET liste avec `q` = filtre ilike sur name/login/description — le MOT DE PASSE n'est PAS filtrable, GET metadata ONLY, `/{id}/reveal` = SEUL endpoint qui retourne le secret — AUDITÉ à chaque appel `password_revealed`, PUT — ne re-chiffre que si password fourni, DELETE). **Isolation par propriétaire : un autre utilisateur (admin compris) obtient 404 partout (un 403 fuiterait l'existence de l'id)**. Rotation de clé → reveal 409 « Vault key changed » (InvalidToken attrapé, audité `password_reveal_failed` — jamais un 500 muet). Frontend : `views/passwords_content.py` (recherche live, dialog EditDialog avec DÉ = génération locale `secrets` 20 chars/4 classes garanties, reveal en dialog avec copie presse-papiers via `navigator.clipboard`), route `/passwords`, nav `nav.passwords` (header.py — le slot Démo 1 est remplacé, les routes /demo-2..8 restent). **PIÈGES : (a) champ password = `ui.input(password=True, password_toggle_button=True)` — fonctionnalité de CONSTRUCTEUR, le prop `password` sur QInput n'existe pas (le champ s'affichait EN CLAIR) ; (b) handler async lié à `table.on('remove', h)` : h reçoit l'ÉVÈNEMENT, la ligne est `e.args` (le pattern `_delete_model` DCIM) — sinon `'GenericEventArguments' object is not subscriptable` ; (c) en ÉDITION le champ password démarre VIDE avec placeholder « inchangé » : on ne renvoie `password` que s'il est rempli (min_length=1 → 422 sinon).

**(3) Découpage de dcim_content.py (v7.96, étape 1)** : extraction par AST des définitions MODULE-LEVEL vers **`views/dcim_assets.py`** (1 205 lignes) — blobs JS/CSS (`_PLAN_JS`, `_MAP_RESIZE_JS`, `_DCIM_TABLE_STYLE`), slots Quasar des arbres, bibliothèque d'images + matching (`_lib_*`), géocodage Nominatim + caches, SVG épingles/maisons + `_div_icon`/`_icon_for`, maths pures (mercator, haversine, cluster layout, fan des salles), `_keep_scroll`. dcim_content passe de 4 646 → 3 573 lignes et ré-importe les noms (`from views.dcim_assets import ...`). **PIÈGE : les segments déplacés gardent leurs imports implicites — `import math` manquait dans le module extrait (`_mercator_px`/`_dist_m`), seul l'E2E l'a attrapé (NameError au build de /dcim/sites) : après un split, vérifier les dépendances externes (`grep -oE '\\b(math|json|asyncio|urllib)\\.')`) + rejouer la suite E2E.** Étape 2 (à faire) : extraire les sections de content() (carte sites / plan racks / dialogs) vers des modules paramétrés par `state`/`cache`/helpers.

**(4) Unification des treeviews — évaluation + plan (pas encore faite, choix délibéré)** : les deux arbres émulés partagent le VOCABULAIRE de rows (kind, selected + classe de flag pour le CSS `:has`, icon v-html/picto, expanded + emit `toggle`, `pagination=0`, `row_key` uid) mais diffèrent en sémantique (sites : 2 niveaux, flags bleu/orange dans le slot ACTIONS ; racks : depth-driven, picto statut coloré + point vert, flags dans le slot NOM). Plan validé : un `components/tree_table.py` avec UN slot générique paramétré par champs de row (flag_class, indent_expr, icon_kind: 'html'|'badge'|'picto', chevron) + une fabrique de rows ; migrer UN arbre, rejouer la suite E2E, puis l'autre. Non fait aujourd'hui : les deux arbres sont les zones les plus sensibles aux interactions (sélection/undo/refresh) et la valeur immédiate est esthétique — à planifier sur une session dédiée.

**(5) Client async — état des lieux + plan (pas encore fait)** : le frontend appelle l'API via le client SYNC httpx (bloque l'event loop pendant chaque requête ; `shared/src/shared/client/async_client.py` existe déjà — utilisé par events_client). Migration progressive : (a) convertir les `@ui.refreshable`/handlers en `async def` et utiliser l'async client dans les VUES à gros volume (settings users/sessions, audit) ; (b) les timers/polls via `asyncio.to_thread` autour du sync client comme transition ; (c) garder le sync client pour les builds de page (ils tournent dans le contexte page, où NiceGUI attend de toute façon). Gain attendu : latence perçue et throughput websocket sous charge ; risque : le pattern refreshable+async a des pièges de contexte (AGENTS v7.52/§4). À faire par étapes avec la suite E2E en filet.

**Suite E2E versionnée + 2FA admin à élévation temporisée (v7.95)** :

**(1) Suite E2E dans le repo** : `scripts/e2e/` — chaque `test_*.py` est un script Playwright STANDALONE joué par **`make test-e2e`** (mot de passe admin lu depuis `.env` SEED_ADMIN_PASSWORD, surcharge `E2E_PW=...` ; `E2E_BASE`/`E2E_API` pour les URLs) contre la stack docker VIVANTE, en UI FRANÇAISE. L'assistant `_e2e.py` fournit `api()/login_token()/open_admin()/nav()/click_tree_row()/check()/finish()/totp_code()` : les fixtures passent par l'API (`zz-*`, cleanup en `finally`), `check()` affiche PASS/FAIL sans lever, `finish()` sort non-zéro. **`login_token()` REFUSE de partir si le compte admin a la 2FA active** (toutes les écritures de fixtures passent par des endpoints admin → 403) — `test_2fa.py` est le seul scénario qui l'active, et il la DÉSACTIVE en finally. Pièges de rédaction E2E : (a) le `textContent` d'un bouton/bouton de nav contient la LIGATURE d'icône (« fiber_manual_recordBaies & salles », « deleteSupprimer ») → matcher par SOUS-CHAÎNE, jamais par égalité ; (b) **le bouton de confirmation des dialogs de suppression s'appelle « Yes »** (le « Supprimer » matché est le TITRE) → fallback « dernier bouton du dialog » ; (c) le navigateur NORMALISE les couleurs inline → toujours la forme rgb() ; (d) dans la vue de baie, les BLOCS RACKÉS sont `cursor:grab` aussi (drag admin) — une puce du catalogue se distingue par le libellé « nU » sans « U<start>-<end> » ; (e) la carte/Leaflet exige de VRAIS événements souris (`page.mouse.click` + `keyboard.down('Control')`), pas des dispatchEvent ; (f) les dialogs Quasar sont `position:fixed` → `offsetParent` est TOUJOURS null — la PRÉSENCE dans le DOM suffit (un dialog NiceGUI fermé en sort) ; (g) les boutons des dialogs EditDialog portent `no-caps` → le texte DOM est « Créer », jamais « CRÉER » ; (h) `page.keyboard.type` APPEND — après une tentative ratée dans un champ, vider via `locator.fill()` sinon le bon code se concatène au mauvais ; (i) un cleanup en `finally` doit tolérer 404 quand le corps du test a déjà consommé sa fixture (`_e2e.cleanup_delete`) ; (j) le bouton « Ajouter une baie » n'existe qu'avec une SALLE SÉLECTIONNÉE dans l'arbre. Scénarios : dot SSE (test_rack_dot), suppression baie gardée (test_rack_delete_blocked), suppression+undo+tablette (test_rack_delete_undo), vue de baie + catalogue (test_rack_view_catalog), salle protégée des 3 chemins + nav renommée (test_room_protection_panel), compteur Éléments SSE (test_rack_device_count), undo renommage/ajout/suppression (test_racks_undo), **déplacement salle sur la carte + Ctrl+Z (test_map_move_undo)**, **2FA complet (test_2fa)**.

**(2) 2FA admin (TOTP) + élévation temporisée** : la 2FA est pour les COMPTES ADMIN et ne change PAS le login — elle GATE les ENDPOINTS ADMIN. Design : `app/core/totp.py` (RFC 6238 stdlib, SHA1/6 chiffres/30 s, fenêtre ±1 — aucune dépendance), colonnes `users.totp_secret/totp_enabled` + `sessions.elevated_until` (révision idempotente `0008_totp`). Endpoints : `POST /auth/2fa/setup` (secret PENDING affiché UNE fois + URI otpauth, admin only), `POST /2fa/enable` (un code VIVANT confirme — et ÉLÈVE la session appelante immédiatement), `POST /2fa/disable` (un code requis, pas juste le mot de passe — et drop `elevated_until` de TOUTES les sessions du compte), `POST /auth/elevate` (code valide → `sessions.elevated_until = now + ELEVATION_TTL_MINUTES`, défaut 30, par SESSION = par navigateur : un 2e onglet reste bloqué), `GET /auth/elevation` (sondage de la jauge). **`require_admin` = rôle + élévation quand `totp_enabled`** — le 403 porte le marqueur STABLE « Elevation required — enter your 2FA code » que le frontend reconnaît (`elevation.is_elevation_error()`). Toute élévation/ratage est AUDITÉ (`TWOFA_ENABLED/DISABLED/FAILED`, `ELEVATED/ELEVATION_FAILED`). Frontend : `components/elevation.py` — **jauge fine (4 px) en HAUT de chaque sub-page** (rendue par `page_header`, seulement admin+2FA : vert→ambre, minutes restantes, bouton « Débloquer » quand expirée ; poll 10 s IN-PLACE via `debug_timer(page_scoped=True)`, JAMAIS de refreshable), **dialog d'élévation créé UNE FOIS par client dans `with_base_layout`** (registre module-level par client.id — PAS dans app.storage.client qui sérialise en JSON), ouvert par le bouton de jauge ET par le handler 403 de `dcim _call` (toast localisé + dialog) ; enrollment sur /account (carte admin : setup → secret+URI+code → enable ; disable avec code). **PIÈGES** : (a) `record` de `app.services` COLLISIONNE avec une locale `record` dans les handlers → UnboundLocalError quand l'audit précède l'affectation (renommer les locales en `rec`) ; (b) insérer un DTO par index de ligne : la classe suivante (Heartbeat) perd son champ (`client` s'est retrouvé dans ElevationStatus) — toujours relire le fichier après insertion ; (c) l'élévation survit au refresh token (elle vit sur la SESSION, pas le JWT) et meurt au logout/revocation.

**Migration complète des dialogs vers les builders (v7.95)** : les ~35 `with dlg.field(...)` restants de dcim_content (site, salle, dims salle, équipement, modèles baie/équipement) et les dialogs IdP utilisent désormais `dlg.text/number/select(...)` (le builder `text()` gère `placeholder`) — homogénéité visuelle garantie. `dlg.field()` reste LÉGITIME pour : le switch `door_lock` (pas de builder switch), les champs password À TOGGLE (`password_toggle_button` est une fonctionnalité de CONSTRUCTEUR de ui.input, pas un prop Quasar), et les rangées label+texte statiques (secret 2FA).

**Passe qualité v7.94 (tests, bug create-model, mutualisations, toast XSS)** : (1) **Tests** : `test_dcim.py::test_rack_status_zrr` (create/patch/read zrr, statut invalide → 422 ; **PIÈGE : ne PAS placer la baie à la création dans ce test — la salle seed n'a pas de dimensions → 422 « room has no dimensions »**) et `test_sse_propagation.py::test_dcim_mutations_reach_sse_subscribers` (chaque mutation DCIM émet `dcim_changed {kind}` vers les abonnés, les deletes GARDÉS (409) n'émettent rien, cleanup ordonné). **Ces tests ont attrapé un vrai bug : `create_rack_model`/`create_device_model` n'émettaient NI `dcim_changed` NI audit** → corrigés dans `api/dcim.py` (record + _notify) avec le membre `AuditAction.DCIM_MODEL_CREATED` ajouté dans `shared/src/shared/enums.py` (**l'enum d'audit est PARTAGÉE via shared — ajouter un membre là, pas dans le backend, sinon 13 tests cassent**). (2) **Toast XSS corrigé (`components/notifications.py`)** : les templates JS de notify/notify_ongoing n'interpolent PLUS title/message dans `innerHTML` — squelette statique puis `toast.querySelector('.toast-title').textContent = ...` ; les messages portent des noms d'objets contrôlés par l'utilisateur (un nom de baie `<img onerror=…>` = XSS stocké). **RÈGLE : jamais de valeur utilisateur dans un template innerHTML.** (3) **Fabrique de flux de suppression `_delete_guarded_flow(kind, obj, precheck=(path, param))`** (portée content) : pré-check d'occupation → toast SANS dialog ; confirm → DELETE → toast ; le kind dérive les clés i18n `dcim.{kind}.delete_blocked/delete_confirm/deleted` et le chemin `/dcim/{kind}s/{id}` ; `_delete_room_flow` = wrapper, `_delete_rack_flow` = fabrique + push Ctrl+Z (undo recreate). (4) **`_summary_card(rows)`** : bloc résumé grisé partagé par les cartes baie (Salle/Site/Position/Éléments) et salle du panneau de propriétés. (5) **Builders de champs EditDialog** (`components/edit_dialog.py`) : `dlg.text/number/select(label, value, ...)` posés avant `track()` — pattern de référence (migrés : dialogs baie édition + création) ; les ~45 `dlg.field()` restants (site/room/device/modèles) se migrent au fil de l'eau, mécanique. (6) **PIÈGE E2E vue de baie** : les BLOCS RACKÉS des élévations portent AUSSI `cursor:grab` (drag admin) et affichent le hostname + « U<start>-<end> » — un test qui vérifie « la puce du catalogue a disparu » doit distinguer la puce (libellé hauteur « nU », pas de « U<start>-<end> ») du bloc racké, sinon faux négatif (`/tmp/catalog_test.py` corrigé en ce sens).

**Vue de baie = catalogue de matériel (v7.92)** : le bouton `dns` du panneau ouvre LA VUE DE BAIE (`_rack_visual`, élargie 920-1080 px) — le bouton `view_module` séparé est SUPPRIMÉ (le dialog d'assignation dédié de v7.91 aussi, remplacé) ; tout le monde peut VOIR, l'assignation reste admin-only dans le dialog. **Le catalogue « matériel disponible » à droite de la vue** (colonne stock existante, enrichie) : chaque puce porte hostname + marque/modèle + hauteur (nU), reste DRAGGABLE vers un U libre, et un **CLIC assigne directement au premier U qui fit sa hauteur** (`_assign_to_free` : premier u tel que u+h-1 ≤ u_size et aucun u+k couvert ; toast `dcim.rack.no_free_u` si aucune place) — PATCH rack_id + position + status active, l'élévation se re-render et la puce quitte le catalogue. **Point vert sur le picto baie de l'arbre** (`dev_counts` par rack via GET devices dans racks_tree) : occupée = point 6 px `#22c55e` en haut-droite du picto, vide = rien ; **`_views_sig` inclut un EMPREINTE des placements d'équipements** `tuple((id, rack_id))` — sans elle l'assignation ne changeait AUCUN champ de la signature et le refresh gardé ne re-renderait pas l'arbre (le point n'apparaissait qu'au poll suivant). **PIÈGE de test : le navigateur NORMALISE les couleurs inline (`#22c55e` → `rgb(34, 197, 94)`) — un sélecteur `[style*="22c55e"]` ne matche JAMAIS le style calculé ; sonder `getComputedStyle` ou la forme rgb()**.

**Suppression de salle INTERDITE si baies + assignation + nav (v7.91)** : (1) `DELETE /dcim/rooms/{id}` lève **409** « Room 'X' still contains N rack(s) » si des baies y sont placées (l'ancien comportement les supprimait en cascade en dé-rackant tout silencieusement). Le flux partagé `_delete_room_flow` (content scope, utilisé par le bouton Supprimer de la carte salle du panneau — footer justify-between, style destructive — ET par l'action remove de l'arbre de /dcim/sites) pré-vérifie : toast `dcim.room.delete_blocked` sans dialogue inutile. `dcim.room.delete_confirm` ne mentionne plus la cascade/stock. La suppression de SITE cascade toujours (comportement inchangé). (2) **Bouton `dns` dans l'en-tête de carte baie du panneau** → `_assign_device_dialog(rack)` : création d'équipement directement racké DANS cette baie — modèle, hostname, n° série, position U préremplie avec le PREMIER U LIBRE (via GET occupancy), le backend arbitre les chevauchements U (409 clair). (3) nav `nav.dcim_racks` renommée « Baies & salles » / « Racks & rooms » / « Racks & Räume ».

**Suppression de baie INTERDITE si équipements rackés (v7.90)** : le DELETE `/dcim/racks/{id}` lève **409** « Rack 'X' still contains N device(s) — move them to stock or another rack first » tant que des équipements y sont rackés (l'ancien comportement les dé-rackait silencieusement en perdant leurs positions U). Le frontend pré-vérifie dans `_delete_rack_flow` (les trois chemins — arbre, bouton panneau, touche Suppr — partagent le flux) : toast d'explication `dcim.rack.delete_blocked` SANS ouvrir le dialogue de confirmation inutile. **Le texte de confirmation `dcim.rack.delete_confirm` ne mentionne plus la mise en stock** (faux désormais) ; les suppressions de SITE/SALLE dé-rackent toujours leurs équipements vers le stock (messages inchangés). Conséquence : **l'undo de suppression ne peut plus rencontrer d'équipements** (une baie ne se supprime que vide) — la limitation « les équipements restent en stock » de v7.89 est caduque. Test backend : delete avec équipement → 409, après dé-rack → 204.

**Tablette + Ctrl+Z généralisé + arbre 340 px (v7.89)** : (1) **responsive < 1000 px** : `__planSizeRow` empile les 3 zones (`flexWrap: wrap`, chacune `flex: 0 0 100%` — arbre 200 px de haut, plan ~55 % du viewport, panneau en hauteur auto), splitters masqués, la page DÉFILE (comportement tablette normal) ; retour au mode 3 colonnes ≥ 1000 px. **PIÈGE : `style.flex=''` est DESTRUCTIF (pas de retour à la valeur d'attribut rendue par le serveur) — `__planSizeRow` mémorise les styles serveur par élément (`el.__sv`, recapturés à chaque rebuild) et les RESTAURE en mode large**. (2) **Ctrl+Z généralisé à TOUTES les actions baie** : la pile porte des CALLABLES d'annulation (`_push_undo(undo)`, `_undo_last()` pop-exécute) — déplacement/rotation (`_undo_prev_placement` : re-PATCH des coordonnées d'avant), AJOUT (le dialog capture le record créé via `_write` — un `_call` qui retourne le payload — et l'undo le supprime), SUPPRESSION (l'undo re-CRÉE la baie avec tous ses champs : id nouveau, **les équipements rackés restent en stock — l'undo ne recrée pas le contenu**), MODIFICATION (panneau + dialog d'édition : re-PATCH des valeurs d'avant). **PIÈGE de portée : `_add_rack_dialog` est défini AVANT `_racks_tab` (portée content()) — les helpers du tab (`_push_undo`) ne sont PAS visibles dedans → NameError silencieux à l'exécution du save ; le dialog pousse directement dans `state.setdefault('rack_undo_stack', [])` (state est partagé, la pile vit dans state)**. (3) largeur par défaut de l'arbre : **340 px** (280 ne montrait pas tout le texte).

**Ligne PLEINE HAUTEUR (v7.88)** : la ligne [arbre | plan | panneau] remplit le RESTE du viewport — `__planSizeRow()` (dans `_PLAN_JS`) mesure `row.top` et pose `row.style.height = innerHeight - top - 16` (min 300 px — en dessous la page défile, responsive normal), appelé par l'observer à chaque patch + sur `resize` ; les colonnes n'ont PLUS de hauteur explicite (elles s'étirent via `align-items:stretch`), la classe `.plan-fullrow` cible la ligne dans les 3 branches. **La hauteur mesurée est POSTÉE vers `/dcim-plan-height`** (uniquement si écart > 5 px) → le FIT serveur (`_plan_scale` lit `dcim-plan-height`) suit le vrai viewport au rebuild suivant — plus de 420 codé en dur. **La poignée de hauteur du plan est SUPPRIMÉE** (élément + son bloc JS mousedown/mousemove/post, obsolète) ; le storage `dcim-plan-height` reste mais est alimenté par la mesure. `plan_h` local supprimé (variable morte).

**Splitters verticaux + pictos baie dans l'arbre (v7.87 — ⚠ PARTIELLEMENT SUPERSÉDÉ par v7.65)** : deux splitters verticaux redimensionnent les colonnes — **[arbre] |split| [plan] |split| [panneau]** — drag 100 % client dans `_PLAN_JS`. ⚠ v7.65 : les clamps 180–480/240–520 et défauts 280/320 d'origine sont remplacés par **min 48 + click-toggle mini(48)↔précédent** et les clés sont **par page** (`dcim-tree-width-{page}`/`dcim-panel-width-{page}`, préfixe page lu d'une classe marqueur posée sur la rangée), avec état replié `dcim-collapsed-{left|right}-{page}` — voir l'entrée v7.65 en tête de §7.5. Le reste (persistance via **`POST /dcim-plan-widths`**, pattern /dcim-plan-height) est inchangé. **PIÈGE remplacement : une ligne à 24 espaces CONTIENT la même sous-chaîne à 20 espaces — compter/remplacer la plus longue d'abord, puis `re.sub` ancré `^ {20}…$` pour la dernière**. Les lignes baie de l'arbre portent un **picto 8×14 px coloré par statut** (même palette `_RACK_STATUS_COLORS` — module-level, partagée plan + arbre — bleu actif, ambre réservé, gris hors service, rouge ZRR) : la ligne et le bloc du plan se lisent identiquement ; les couleurs voyagent dans la row (`color`/`bcol`) et le slot Vue les rend en `:style` (une modification de statut via SSE repeint le picto en direct).

**Arbre = boîte de sélection À GAUCHE du plan (v7.86)** : `/dcim/racks` = UNE carte, UNE ligne : **[arbre 260 px] [plan (flex)] [panneau 300 px]** — l'arbre vit dans la ligne du plan dans les TROIS branches (dessiné, placeholder sans salle, salle sans dimensions), même hauteur que l'espace plan (la poignée de resize le synchronise en direct dans son mousemove JS, comme le panneau), scroll vertical propre. **PLUS de boutons d'action dans l'arbre** (vue/édition/suppression vivaient dans un slot d'actions supprimé — tout est dans le panneau de propriétés : bouton vue, Save, Supprimer, touche Suppr) ; **les FLAGS de sélection site/salle (utilisés par le CSS de surlignage `:has`) sont DÉPLACÉS dans le slot de la cellule NOM** (`_RACKS_TREE_NAME_SLOT`) qui portait déjà le flag baie — le slot d'actions les emportait. Le bouton « Décrire la salle » (salle sans dimensions) est SUPPRIMÉ — le panneau édite les dims en ligne ; l'appel `racks_tree()` autonome après `room_plan()` est retiré (l'arbre est rendu DANS room_plan, refreshable indépendant inchangé).

**Statut ZRR + bouton Ajouter déplacé (v7.85)** : les baies ont un 4e statut `zrr` — pattern pydantic `^(active|reserved|decommissioned|zrr)$` dans les DTOs partagés (RackCreate/RackUpdate), options de statut partout (dialog édition, dialog création, panneau de propriétés), et couleur de bloc rouge `#fee2e2/#ef4444` sur le plan. **Le bouton « Ajouter une baie » vit dans l'en-tête de la carte PLAN (groupe de droite, au-dessus du panneau de propriétés)** — retiré de l'en-tête de l'arbre.

**Suppr + boutons panneau baie (v7.84)** : la touche SUPPR avec une baie sélectionnée sur le plan ouvre le dialogue de confirmation de suppression (`_plan_key` — le handler clavier du plan, ASYNC car le flux attend le confirm ; **PIÈGE : `e.key.name` vaut `'Delete'` AVEC MAJUSCULE — comparer en `.lower()`** ; ui.keyboard ignore les inputs par défaut, la frappe dans les champs du panneau ne déclenche rien). Le flux `_delete_rack_flow(rack)` est EXTRAIT du handler d'arbre et réutilisé par : l'action d'arbre, la touche Suppr, et le bouton Supprimer du panneau de propriétés (footer `justify-between`, Supprimer à gauche `color=negative`, Enregistrer à droite — RACKS uniquement, pas de bouton supprimer sur la carte salle). **Petit bouton `view_module` à droite du nom de la baie en tête du panneau** → `_rack_visual(rack)` (même icône/tooltip que l'action d'arbre, visible pour tous).

**Ancre RELATIVE au conteneur, pas au viewport (v7.83, fix « la carte bouge toute seule après le scroll de la sub-page »)** : l'ancre stockait `cvx/cvy` en coordonnées VIEWPORT — l'ascenseur de la SUB-PAGE déplace le wrap dans le viewport, l'ancre devenait PÉRIMÉE et le rebuild suivant (commit de zoom, sélection, SSE) repositionnait le plan « tout seul » d'exactement le delta de scroll de page. L'ancre stocke désormais `offx/offy` = position du point ancré RELATIVE au conteneur scroll (immuable au scroll de page) : `d = offx - fx*W` (le `sr.left` se simplifie des deux côtés). Pareil pour l'ancre centre (offx = clientWidth/2) et la conversion post-apply. Mesuré : relx/rely (canvas vs conteneur) IDENTIQUES à travers scroll de page 400 px + 700 px + rebuilds. **Le bouton « Modifier les dimensions » de l'en-tête du plan est SUPPRIMÉ (v7.83)** — le panneau de propriétés édite les dims en ligne ; le bouton « Décrire la salle » de la branche sans dimensions reste (affordance quand il n'y a pas encore de plan).

**Vue PERSISTANTE à travers tous les rebuilds (v7.82, fix « recentrage périodique »)** : mesuré sur une session SILENCIEUSE — 0 mutation DOM en 45 s, vue stable, SSE sain : la page ne RECENTRE JAMAIS toute seule ; le « recentrage toutes les x secondes » venait des rebuilds déclenchés par les SSE `dcim_changed` (sessions de test en parallèle, autre navigateur) APRÈS EXPIRATION de l'ancre (>30 s) : le rebuild remettait la vue au centré par défaut. Fix : (1) l'ancre CENTRE est PERMANENTE (plus d'expiry ; seule l'ancre CURSEUR d'une geste reste 1,5 s) ; (2) chaque application convertit la vue résultante en ancre centre persistante (recapture par tick pendant une geste, la dernière vue gagne) → un SSE à J+60s restaure la vue zoomée/pannée À L'IDENTIQUE (mesuré : x/scroll/translate inchangés à travers un PATCH externe après 35 s d'inactivité) ; (3) le bouton « ajuster » est le SEUL recentrage explicite → `_zoom(0)` clear l'ancre ; (4) **PIÈGE `ui.run_javascript` dans un handler SYNCHRONE : la coroutine n'est JAMAIS attendue (silencieux, pas de warning à l'exécution) — le clear d'ancre du fit et les marqueurs de centrage de `_tree_click` étaient MORTS (translate résiduel au fit, centrage inopérant) → rendre le handler `async` et `await`er le run_javascript**.

**Ancre translate : le cas géométriquement impossible pour le scroll (v7.81, fix « décalage à 250 % »)** : quand le canvas TIENT dans l'espace et que l'ancre exige `d < 0` (canvas à GAUCER de l'origine de scroll — curseur sur un objet de la partie droite de la salle qui grossit), le scroll est IMPOSSIBLE (pas d'origine négative) : l'ancienne branche clampait à `ml=0`, l'objet DÉRIVAIT à chaque tick puis SAUTAIT sous le curseur au cran où le débordement apparaissait enfin — « quand on arrive au zoom 250 %, tout se décale » (250 % = le cran de débordement chez l'utilisateur). Fix : 3 régions par AXE dans `__applyPlanAnchor` — `d>=0` → marge ; `d<0` + débordement → scroll ; `d<0` + ça tient → **`transform: translate(d)`** (le canvas pend au-delà de l'origine de scroll, rogné — exactement un viewport de carte). **Continuité prouvée : au passage en débordement le scroll prend `-d` et le translate revient à 0 — position identique, zéro saut (mesuré blkOff 0,0 à travers la transition, Chromium ET Firefox)**. Le translate est en px PRE-zoom (multiplié par zf comme les marges — vérifié empiriquement : translate(dv/zf) place l'objet au pixel). Test reproductible : `POST /dcim-plan-height 900` → la salle tient verticalement → survol de la baie la plus à DROITE → le tick 144 % active `translate(0, -22.5px)`.

**Centrage sur sélection + fix du saut de zoom au passage du fit (v7.80)** : (1) **sélection baie/salle dans l'ARBRE → le plan SCROLLE pour centrer l'objet** (marqueur `window.__planCenter` posé serveur avant le refresh, consommé UNE fois par l'observer dès qu'un canvas existe — rebuild fire-and-forget ; cible = `.room-plan-sel` (classe posée sur le bloc sélectionné) sinon le canvas entier pour une salle). Les clics tree posent AUSSI `window.__planAnchor = null` : la fraction d'ancre appartient à l'ancienne vue. (2) **PAS de recentrage au zoom 1.0** : la branche « retour au fit → marges effacées + scroll 0 » faisait SAUTER tout le plan quand un dézoom traversait exactement 100 % (fx 0.61→0.73 mesuré) — le bouton « ajuster » est le seul recentrage explicite. (3) **Ancre CENTRE (30 s) pour les pans** : un listener `scroll` en capture sur `.room-plan-scroll` enregistre l'ancre du CENTRE DE VUE à chaque pan utilisateur ( ignoré tant qu'une ancre CURSEUR de geste est fraîche <1,5 s — les scrollLeft que NOUS posons ne doivent pas écraser l'ancre curseur) → tout rebuild ultérieur (SSE, commit, sélection) restaure la vue pannée au lieu de snapper au centré par défaut. Fraîcheur : curseur 1,5 s / centre 30 s (`a.center`).

**Salle cliquable sur le plan + hauteur STRICTEMENT constante (v7.79)** : (1) clic sur le FOND du canvas = la SALLE devient l'objet sélectionné — le clic retire la sélection de baie (le panneau revient sur la carte salle) mais **ne désélectionne JAMAIS la salle elle-même** (première version en toggle 2 clics : un seul clic n'importe où VIDAIT le plan, vécu comme un bug par l'utilisateur ; la salle se désélectionne par re-clic sur sa ligne dans l'arbre, le toggle des tables). Le clic d'un BLOC bulle jusqu'au canvas : le handler canvas lit le DRAPEAU DOM `__planClickOnBlock` — posé FRAÎCHEMENT par un listener capture à CHAQUE clic selon la vraie cible ; **les clics sur les BORDS sont avalés en capture JS** (un drag de bord finit par un click sur la poignée, qui désélectionnait la salle). **PIÈGE : la 1re implémentation posait un LATCH serveur (`state['rack_click']`) dans le handler de bloc, consommé par le handler canvas du même clic — mais NiceGUI RE-DELIVRE les évènements mis en file PENDANT un rebuild : le clic bloc (qui déclenche _select_rack → rebuild) était traité DEUX FOIS, le latch reposé après consommation mangeait le VRAI clic fond suivant (symptôme : « il faut deux clics pour désélectionner la baie », reproduit Chromium ET Firefox) — un drapeau DOM re-écrit à chaque clic ne peut jamais être périmé.** (2) la hauteur de la LIGNE plan+panneau est IDENTIQUE dans les 4 branches : en-têtes à `min-height:39px` partout (l'en-tête dessiné avec ses boutons zoom faisait 39px, les autres 27 → la page sautait de 12px à chaque sélection), panneau `height:{plan_h}px` au lieu de `align-self:stretch` (un panneau au contenu plus haut que le plan étirait la LIGNE au-delà de la hauteur du plan — scroll interne à la place), la poignée de resize synchronise le panneau en direct dans son mousemove JS ; la branche « salle sans dimensions » rend AUSSI la structure complète (placeholder hauteur fixe + panneau) pour les viewers, plus de carte absente. (3) **PIÈGE `_room_racks` avec salle désélectionnée** : `params={'room_id': None}` part en `room_id=` VIDE → 422 backend, l'ApiError remontait à travers `_views_sig` et TUAIT `_refresh_views` en pleine mutation (plan figé sur l'ancien état, désélection invisible) — ne PAS passer le param quand None. **PANNEAU DE PROPRIÉTÉS (v7.78)** : à DROITE du plan, carte TOUJOURS visible de 300 px (`props_panel`, refreshable) — la carte plan devient une ligne `ui.row` : wrap du plan en `flex:1 1 auto;min-width:0` + panneau `flex:0 0 300px` (même structure dans la branche placeholder sans salle, sinon la page saute à la sélection). Contenu selon la sélection : **baie sélectionnée** (`_rack_props_card`) = résumé lecture-seule (salle, site, X/Y) + champs éditables inline (nom, position, statut, propriétaire, tenant, coût, face avant) ; **salle sans baie** (`_room_props_card`) = résumé (type, nb baies) + nom/type/L/l/h éditables (PUT `/dcim/rooms/{id}`) ; **rien** = placeholder `dcim.props.none`. Pattern du shell EditDialog sans dialog : `field-label` au-dessus du contrôle, footer `card-footer` bouton Enregistrer GRISE tant qu'aucun champ ne diffère de sa valeur initiale (`_init` + `_sync` sur `on_value_change`), PATCH → notify → `_refresh_views()`. Non-admin : champs `.disable()` + bouton caché. **`_views_sig` inclut les champs éditables** (nom/owner/cost des baies, nom/kind de la salle) sinon le rename ne changeait pas la signature et le refresh gardé ne re-renderait ni panneau ni arbre. **ESPACE PLAN type carte (v7.73)** : la salle est matérialisée par son RECTANGLE (canvas blanc centré) dans un ESPACE de hauteur persistée par utilisateur (`POST /dcim-plan-height`, défaut 420 px comme la carte, **poignée de coin partagée** `.dcim-map-resize-handle`, drag 100 % client injecté par `run_javascript`) ; **ZOOM ROULETTE ANCRÉ CURSEUR, 100 % CLIENT (v7.77, modèle Leaflet)** — le point de salle sous le curseur RESTE sous le curseur, un tick ne fait JAMAIS d'aller-retour serveur. (1) Le listener wheel de `_PLAN_JS` applique la propriété CSS **`zoom`** sur le canvas (zoom change le LAYOUT contrairement à `transform` : l'overflow du conteneur scroll est réel) : `style.zoom = __planZ / R` où `R` = zoom de rendu exposé par la custom property `--plan-zoom` du canvas et `__planZ` la valeur client (pas de 1,2 par tick, bornes 0,5–4,0, arrondi 2 décimales = les boutons) ; puis ancre immédiate en FRACTIONS (`__planAnchor = {fx, fy, cvx, cvy, ts}` — indépendante du facteur) et **UNIVERSELLE, canvas à l'échelle compris** (Leaflet ancre aussi quand tout est visible : garder le canvas centré dans la zone fit faisait DÉRIVER l'objet sous le curseur à chaque tick — le symptôme « tout se décale dès qu'on zoom/dézoome ») : `d = cvx - fx*W - sr.left`, `marginLeft = max(0, d)/zf` + `scrollLeft = max(0, -d)` (idem vertical) → `canvas.x = sr.left + d` exactement ; **la MARGE posée sur l'élément zoomé est en px PRE-zoom, le layout la MULTIPLIE par zf — diviser par `planZf()` sinon dérive de précisément zf à chaque tick (40 px mesurés à 1,2)** ; `scrollLeft/Top` sont côté conteneur NON zoomé, sans compensation. Retour au fit exact (Z=1) → marges effacées + scroll 0 (recentrage). Le label % (`plan-zoom-label`) est mis à jour en direct côté client. (2) **COMMIT différé** : 400 ms après le dernier tick, le JS clique le bouton caché `.plan-zoom-commit` → `_commit_zoom` lit `window.__planZ`, pose `state['plan_zoom']`, `_refresh_views()` re-render À l'identique (la signature inclut plan_zoom) et le `MutationObserver` résorbe `style.zoom` (le serveur rend exactement le zoom déjà affiché : zéro changement visuel, mesuré W/fx/marges/scroll identiques). (3) Le `MutationObserver` (debounce rAF, `childList subtree` sur body — les changements d'ATTRIBUTS ne le déclenchent pas, pas de boucle) réconcilie à chaque patch : commit atterri (`__planZ == R`) → zoom CSS cleared + `__planPending=false` ; zoom changé par le SERVEUR (boutons/fit, `!__planPending`) → le client ADOPTE (sinon le bouton + semblait ne rien faire : zoom CSS contrebalançait le rebuild) ; rebuild étranger (SSE/sélection) pendant la fenêtre pending → le zoom client est RÉAPPLIQUÉ sur le canvas frais (continuité visuelle, mesuré). Fraîcheur ancre 1,5 s : après la geste l'utilisateur panne librement. (4) **Conversions pré/post-zoom** : `planZf()` = `__planZ / R` ; les coordonnées SOURIS/rect sont post-zoom, les `style.left/width` et le SVG guides (enfants du canvas zoomé) sont PRE-zoom → `planRect()` (rect/zf) pour les dims, `rel()` divise par zf (`__planEvt` en px de rendu, le serveur convertit sans savoir le zoom), le drag baie convertit `(clientX - offX - rr.left) / zf` avant clamp/style. **PIÈGES (tous mesurés)** : (a) un tick = un rebuild serveur (même avec ancre) = clignotement à chaque geste multi-ticks, les boucles de retry d'ancre aux offsets figés SE COMBATTAIENT ; (b) `ui.timer(0.3, cb, once=True)` créé dans un handler d'évènement async NE SE DÉCLENCHE JAMAIS ; (c) lire le DOM côté serveur race les rebuilds (null sur l'élément absent) ; (d) CSS `zoom` requiert Firefox ≥ 126 (standardisé, Chromium/WebKit OK). ; **BORDS DE SALLE DRAGGABLE** (droite/bas, `.room-edge-*`) : preview live client, mouseup synthétique → `_edge_resized` PUT width_m/length_m avec **CLAMP au min = emprise des baies placées** — **l'edge se lit dans la CLASSE, PAS un attribut data-\*** (NiceGUI ne rend pas les props data-\* sur les divs simples, mesuré : getAttribute('data-edge') toujours null) ; le fit (`_plan_scale`) se calcule sur la hauteur de l'espace ; **DOCUMENTS retirés de l'arbre** (le trombone disparaît — les attachments seront une capacité transverse des objets DCIM, traités ailleurs). (5) **ZOOM du plan (v7.71)** : boutons −/%/+ dans l'en-tête (pas de 25 %, plage 0,5–4,0) + bouton « ajuster » (icône `fit_screen`) quand le zoom ≠ fit ; `_plan_scale` multiplie l'échelle fit par `state['plan_zoom']` — TOUS les consommateurs (rendu, drop, clic droit) suivent automatiquement ; le plan REBUILD est instantané (pas de tuiles contrairement à Leaflet) ; à fort zoom le canvas dépasse la carte → wrapper `overflow:auto; max-height:560px` (scroll interne, les coordonnées drop/restent canvas-relatives car `getBoundingClientRect` tient compte du scroll). (4) **ARBRE sites > salles > baies** (`racks_tree`, pattern treeview émulé 3 niveaux) remplace les combos de filtre ET **l'ancienne table des baies (supprimée v7.70)** : l'arbre EST la liste des baies — chaque ligne baie porte ses actions (élévation/édition/fichiers/suppression, slot `_TREE_ACTIONS_SLOT`, la ligne porte le dict `rack` complet). Ordre de la page : **PLAN en haut** (placeholder de hauteur fixe sans sélection), **arbre en dessous**. Clic salle → pilote le plan (flag orange), clic baie → sélection plan+arbre (flag bleu ; une baie d'une autre salle BASCULE le plan), chevron = plier/déplier, ligne site = toggle uniquement (`@click.stop`), bouton Ajouter dans l'en-tête de l'arbre. Toute sélection/change passe par `_refresh_views()` (plan + arbre). Pièges supplémentaires : **Pièges DCIM (v7.50, corrigés)** : (1) `ui.select` de NiceGUI 3 prend `on_change` en kwarg du constructeur — `on_value_change` n'existe qu'en MÉTHODE sur ValueElement (`ui.tabs().on_value_change(...)` OK, `ui.select(..., on_value_change=...)` TypeError) ; (2) FastAPI : `param: int | None` SANS `= None` est un paramètre REQUIS, pas optionnel — les filtres des listes `/dcim/*` doivent être `param: int | None = None` ET placés APRÈS les dépendances (sinon SyntaxError) ; (3) sur les POST qui retournent le record avec des champs calculés lisant une relation (`u_size` → `rack_model`, `height_u` → `device_model`), ATTACHER le modèle déjà chargé (`rack.rack_model = model`) : sur un record fraîchement créé le `lazy="joined"` ne s'applique pas et le sérialiseur pydantic (threadpool) lazy-load hors contexte async → `MissingGreenlet` ; (4) le watcher d'onglet lazy (`_activate`) doit être défini AVANT le bloc `ui.tabs` (l'évènement de valeur initiale du binding `ui.tab_panels` déclenche le lambda pendant la construction).
- **Debug strip header (v7.52, UI_DEBUG=1)** : `header.frame()` rend au CENTRE du header ce que la page courante scrute — timers déclarés via `views/_common.debug_timer(interval, callback, label)` (« label@Ns », registre par client vidé à chaque build de page dans `with_base_layout`), tous les `*_refresh_counter` du storage, et l'état SSE (seq/ev/rc). `UI_DEBUG=1` dans `.env`/compose pour activer ; pour qu'une page apparaisse dans le strip, ses `ui.timer` doivent passer par `debug_timer` (dcim, heartbeat et identity-watch le font).**⚠ OBSOLÈTE (v7.53) : le header n'est construit QU'UNE fois par chargement complet (SPA) → le strip header cumulait les watchers de toutes les pages visitées sans jamais bouger. Le bandeau vit désormais dans `page_header()` (v7.53) : rendu en HAUT DE PAGE à chaque build de sous-page (reset naturel), `debug_timer(page_scoped=True)` annule les timers de la page précédente (ui.timer n'est PAS un élément : le clear() de sub_pages ne les annule JAMAIS — chaque page visitée pollait à jamais), `page_scoped=False` pour la machinerie per-client (heartbeat, identity-watch) qui survit aux navigations.
- **Dialogs vs refreshables — le canary de NiceGUI (v7.53, bug « les popups se ferment toutes seules »)** : `ui.dialog()` attache un élément-canary au contexte de CRÉATION via weakref.finalize — quand ce conteneur est vidé (refresh d'une table : poll 30 s, évènement SSE), le canary est GC et le dialog **se supprime lui-même, même après move()**. Un dialog ouvert depuis un clic de ligne de table vit donc dans le refreshable et meurt au premier refresh. Fix : créer le dialog DANS un conteneur stable hors refreshables — `dcim_content` enregistre `app.storage.client['dialog_anchor'] = ui.column()` au build de page et `EditDialog`/`_dialog_scope()` créent le dialog à l'intérieur (le canary y vit aussi). **Tout dialog ouvert depuis un contexte refreshable doit être créé dans l'ancre (ou au build de page, comme le dialog create de l'onglet users).** **Dirty tracking générique (v7.65)** : `EditDialog.track(*controls)` enregistre les contrôles et `footer()` grise le bouton Enregistrer tant qu'AUCUN champ ne diffère de sa valeur initiale (capturée à l'enregistrement ; revert → se regrise). Sans `track()`, le bouton reste actif (dialogs sans formulaire : uploads, photos). TOUT dialog d'objet doit passer par ce shell : DCIM (site/salle/baie/équipement/modèles/clone) et les IdP (edit + create, migrés v7.65 depuis leurs raw `ui.dialog` login-card) ; les dialogs users/roles gardent leur pattern propre (déjà conforme visuellement). Footer = rangée `w-full justify-end` : Annuler (outline) + Enregistrer/CRÉER (`save_label=t('common.create')` en création), en BAS À DROITE de la carte.
- **Boutons design system (v7.53)** : la recette de référence est `.props('no-caps')` SANS `flat` — le prop `flat` de Quasar rendait le texte `--primary` (sombre) sur le fond `--primary` du CSS `.button-primary` (noir sur noir, constaté en style calculé). Le dark theme inverse `--primary`/`--primary-fg` via `body.body--dark` (ligne ~1638) : ne JAMAIS coder les couleurs en dur.
- **ui.select NiceGUI 3 (v7.53, bug « [object Object] »)** : les options d'un select sont un dict `{clé: libellé}` ou une liste de chaînes — **PAS une liste de dicts {label, value}** : `_values` devient alors la liste des dicts eux-mêmes → le champ affiche `[object Object]` et `value=<id>` lève `ValueError: Invalid value`. Avec le dict, la clé EST la valeur stockée.
- **Carte des sites /dcim (v7.53)** : `ui.leaflet` (NiceGUI, tuiles OSM) + géocodage Nominatim (`_geocode` — User-Agent identifié obligatoire sinon 403, cache module-level infini, repli sur la partie « code postal + ville » de l'adresse quand l'adresse exacte ne résout pas). La carte se rend DANS `sites_table` (refreshable) : rendue si des sites géocodent OU si admin ; marker tooltip via `map_el.marker(latlng=...).run_method('bindTooltip', nom)`. **GPS + clic droit (v7.53)** : `sites.latitude/longitude` (nullable, révision `0003_site_coords` — idempotente : la baseline 0001 fait `create_all` avec les modèles COURANTS, donc la révision inspecte les colonnes et n'add_column que si absentes, pattern à suivre pour toute révision ALTER). Le clic DROIT admin sur la carte (`map-contextmenu`, `e.args['latlng']`) ouvre le dialog Add Site prérempli : lat/lng du point cliqué + adresse reverse-géocodée (`_reverse_geocode` Nominatim `/reverse`, User-Agent identifié, cache par coords arrondies, `asyncio.to_thread` car urllib bloque). Les coordonnées STOCKÉES priment sur le géocodage d'adresse dans `_site_coords` ; l'admin voit un hint « Right-click on the map... » sous le titre de carte. **Géocodage backend à la création (v7.53)** : `app/core/geocode.py` (Nominatim, UA identifié, cache module-level incluant les échecs, `asyncio.to_thread`) — `create_site` géocode l'adresse quand aucun GPS n'est fourni ; `update_site` retente quand l'ADRESSE change et que les coords sont encore NULL (backfill des sites pré-GPS : re-soumettre la même adresse suffit). **La carte ne se rebuild PLUS à chaque poll (v7.53)** : `sites_map` est un refreshable SÉPARÉ de `sites_table`, gardé par une signature `(id, name, lat, lon, address)` — inchangée = zéro rebuild (l'élément `ui.leaflet` recréé remettait zoom/pan aux valeurs initiales toutes les 30 s/SSE) ; la VUE survit aux vrais rebuilds via `map-moveend` (NiceGUI émet `{center, zoom}`) capturé dans `state['map_view']` et réinjecté en center/zoom au rendu. **Carte interactive v7.54 (labels, sélection, clusters)** : (1) **libellé de code permanent** au-dessus de chaque pin = `bindTooltip(code or name, {permanent: True, direction: 'top', className: 'site-code-label'})` — **les run_method de layer AVANT l'évènement `init` de la carte sont des no-ops (NullResponse)** : les binder dans un task `await map_el.initialized()` (les tooltips de la version précédente ne s'affichaient donc jamais). (2) **clusters sans plugin** : `_cluster_layout` (Python, greedy, `_CLUSTER_PX=48` px écran via Web-Mercator `_mercator_px(lat, lon, zoom)`) groupe les sites qui se chevauchent au zoom courant → `generic_layer(name='circleMarker', args=[{lat,lng}, {radius:18,...}])` (kwargs ! GenericLayer est kw_only) + tooltip permanent `cluster-count` avec l'effectif ; clic sur un cluster (proximité `_CIRCLE_PX` sur `map-click`, les clics de layer se propagent à la map) → `flyTo(zoom+2)` ; le layout ne re-render que si sa signature change au moveend (`state['layout_sig']) — la signature doit être calculée sur le MÊME input que le rendu, `_fan_stacked_rooms(_located_rooms())`, pas sur `_located_sites()` : les deux ne matchaient jamais et CHAQUE zoom reconstruisait la carte entière → clignotement des tuiles, v7.61.3). **Le zoom ne REBUILD plus la carte (v7.61.3, clignotement corrigé)** : les layers zoom-dépendants (clusters + épingles de salles) sont extraits dans `_cluster_layers_draw(m, rooms_loc, zoom, binds)` / `_cluster_layers_clear()` — au moveend, seuls ces layers sont retirés/redessinés SUR LA CARTE VIVANTE (`state['cluster_layers']`, run_method directs car la map est déjà initialized) ; l'élément `ui.leaflet` et ses tuiles ne sont jamais recréés pendant un zoom (les cercles de zone des sites, géographiques, ne dépendent PAS du zoom et ne bougent pas ; le halo de sélection suit via `_redraw_halo`). **Le changement de DONNÉES ne rebuild plus la carte non plus (v7.64, latence post-dépôt corrigée)** : après un dépôt de salle, le SSE `dcim_changed` → `_refresh_sites` voyait la signature bouger → `sites_map.refresh()` → l'élément `ui.leaflet` recréé → LES TUILES SE RECHARGEAIENT (la latence ressentie n'était PAS le toast, c'était le reload des tuiles). Les cercles de zone sont extraits dans `_zone_layers_draw`/`_zone_layers_clear` (trackés dans `state['zone_layers']`) et `_redraw_map_layers()` redessine zones + clusters + halo SUR LA CARTE VIVANTE ; fallback `sites_map.refresh()` seulement si la carte n'est pas initialisée. L'élément carte survit maintenant aux dépôts (même id DOM). (3) **sélection bidirectionnelle** : clic ligne (`table.on('rowClick')` — NiceGUI re-émet en camelCase, `e.args` est une LISTE [evt, row, index] → row = `e.args[1]`) → `_select_site` : flag `selected` dans les rows + slot `_SITES_ACTIONS_SLOT` (flag caché `site-sel-flag` + `@click.stop` sur les boutons d'action pour ne pas sélectionner en éditant) + highlight CSS `tr:has(td .site-sel-flag)` ; clic pin (proximité `_CLICK_PX` sur `map-click`) → même sélection ; clic sol vide → `_deselect_site`. **Le halo de sélection s'ajoute/se retire DYNAMIQUEMENT sur la carte vivante** (`map_el.generic_layer` + `remove_layer`, `state['halo']`) — **NE JAMAIS rafraîchir la carte pour une sélection : `refreshable.refresh()` est FIRE-AND-FORGET (tâche de fond), tout `state['map_el']` lu juste après est l'ANCIEN élément** (bug réel : flyTo sur une carte supprimée) ; `flyTo` direct fonctionne car la carte est déjà initialisée. **Tooltips qui clignotent (v7.55, bug « flicker »)** : le bandeau debug `UI_DEBUG=1` faisait un `@ui.refreshable banner.refresh` **chaque seconde** — tout rebuild NiceGUI démonte/remonte les PORTAILS Quasar de la page : chaque `q-tooltip` se fermait/rouvrait (9-12 flips en 4 s, mesuré par rAF ; rythme exactement 1,0 s). Fix : le bandeau construit ses 3 chips UNE FOIS et le timer 1 s ne fait que `label.set_text(...)` — **tout refreshable à cadence courte fait clignoter TOUS les tooltips de la page ; mettre à jour le texte des éléments en place**. **Carte v7.55** : hauteur 420 px ; le rond de sélection d'un site ENGLOBE toutes ses salles (`_site_ring_radius` : rayon en px écran au zoom courant = distance max site→salles + 14, recalculé à chaque rebuild de carte après flyTo — le render stocke `state['map_view']` car moveend ne le met à jour qu'après interaction). **Recherche sur la carte (v7.57.1)** : input en surimpression haut-gauche de la carte (`_map_search`) — ville OU adresse complète (Nominatim via `_geocode`, cache module-level), Entrée/bouton → `flyTo(loc, 13)` ; sans résultat → toast warning. **Le handler doit être `async` et attendre `asyncio.to_thread(_geocode, ...)` DIRECTEMENT (contexte d'évènement préservé) : une tâche détachée a un slot stack VIDE — `t()`/`notify()` y plantent (RuntimeError constaté)**. La saisie survit aux rebuilds (`state['map_query']`), l'input est ignoré par `ui.keyboard` (ignore input/textarea par défaut) donc la frappe ne perturbe pas le Ctrl-move. **Carte redimensionnable (v7.57)** : poignée en bas à droite (`.dcim-map-resize-handle` dans `.dcim-map-wrap`), drag 100 % client (listeners délégués sur document, gardés `window.__dcimMapResize`, pattern du splitter sidebar), hauteur bornée 260–900, POST final `/dcim-map-height` (main.py, stocké `app.storage.user['dcim-map-height']`, par utilisateur) ; chaque changement de hauteur dispatche `new Event('resize')` → Leaflet `trackResize` recolle les tuiles. **LA HAUTEUR VIT SUR LE WRAPPER, JAMAIS SUR L'ÉLÉMENT LEAFLET** : chaque `moveend` fait re-pousser par NiceGUI les props (et le STYLE côté serveur) de l'élément leaflet — une hauteur client posée sur l'élément carte était écrasée (snap back, bug réel mesuré : 580→420 au mouseup) ; le wrapper n'est jamais mis à jour par NiceGUI donc le drag tient, la carte suit en `height: 100%`. **Salles empilées / fan-out (v7.56.1, bug « une salle invisible »)** : des salles aux coords IDENTIQUES (héritées du site) se dessinaient l'une derrière l'autre — seule la dernière était visible/cliquable. `_fan_stacked_rooms` étale chaque groupe de points identiques sur un petit cercle (~22 px au zoom de référence 16, offsets convertis en LATLNG → positions STABLES entre les rebuilds, ordre trié par id) ; le hit-test (`state['map_rooms']`), le halo de salle ET le rayon du cercle d'ensemble du site (`_site_ring_radius`) utilisent la position AFFICHÉE (fan) et non le point vrai, pour rester alignés avec ce que l'utilisateur voit — le fan de 22 px au zoom de référence ~176 px à zoom max dépassait sinon le cercle. **Couleurs de sélection (v7.56)** : cercle pointillé BLEU `#3b82f6` pour les sites, ORANGE `#f59e0b` pour les salles (`_halo_layer(color=...)`) ; bandeau de ligne : bleu pour la table sites (`site-sel-flag`), orange pour la table salles (`room-sel-flag`, `_ROOMS_ACTIONS_SLOT` dérivé du slot sites — la classe du flag caché est ce que le CSS `tr:has(td .flag)` cible, d'où un slot par table). Sélection d'une salle = ligne salle orange + ligne site bleue en même temps. **Salles sans GPS (v7.55.2)** : révision `0005_room_coords_backfill` — one-shot UPDATE des rooms NULL → coords du site parent (les rooms d'un site sans GPS restent NULL) ; le frontend a le MÊME fallback à l'affichage (`_room_coords` : coords de la salle, sinon `_site_coords(site)` — utilisé par `_located_rooms`, `_select_room`, `_redraw_halo` et le prefill du dialog d'édition), donc toute salle placable s'affiche même sans coords stockées. Déplacer le site ne déplace PAS ses salles héritées (l'héritage n'est pas une FK vivante) — déplacer les salles une à une ou les re-soumettre sans coords. **Cercle de sélection v7.55.1** : le rayon du cercle pointillé est en PIXELS ÉCRAN — il doit être RECALCULÉ à chaque changement de zoom (`_redraw_halo` branché sur `map-moveend`, appelé APRÈS la mise à jour de `state['map_view']`) : le flyTo de sélection change le zoom sans forcément changer le layout des clusters (aucun rebuild), le cercle restait au rayon du zoom précédent et n'englobait plus les salles (cas réel : IUT/ripon room, salle à ~30 px au zoom campus ratée par un cercle de 24 px). **Table arborescente sites+salles FUSIONNÉES (v7.62)** : les deux tables de /dcim/sites n'en forment plus QU'UNE — treeview ÉMULÉ en lignes plates (QTable n'a pas de mode tree natif et le tree-data d'ag-Grid est ENTERPRISE-only) : ligne site (SEUL le chevron émet `toggle` avec `@click.stop` — le @click.stop ne doit JAMAIS envelopper le nom, cliquer le nom d'un site doit toujours le sélectionner via rowClick ; `_toggle_site` bascule `state['collapsed_sites']` puis refresh + `_keep_scroll()`), puis ses lignes salles INDENTÉES (padding-left 30px dans le slot `body-cell-name` `_TREE_NAME_SLOT`, `v-html` pour les pictos). `row_key='uid'` = `site-{id}`/`room-{id}` (les ids sites/rooms peuvent entrer en collision), **`pagination=0`** obligatoire (le défaut Quasar paginerait les salles hors de leur site). Le flag de sélection est dans `_TREE_ACTIONS_SLOT` : bleu (site) / orange (salle) selon `props.row.kind`, même CSS `:has`. Événements séparés par type : site = `edit`/`remove`/`addroom` (le bouton « ajouter une salle » vit dans les actions de la ligne site), salle = `editroom`/`removeroom` (`_act` dérive le tooltip de `dcim.tip.{event}` — clés dédiées). `_select_room` fait un `collapsed_sites.discard(site_id)` avant le refresh : une salle sélectionnée (clic ligne OU pin carte) déplie toujours son site. Historique (v7.60.1, remplace) : plus de combo — la table des salles suivait la ligne sélectionnée dans la table des sites ; en-tête `dcim.rooms.of`, hint si aucune sélection. **Carte interactive v7.55 (salles, déplacement, zoom solo)** : (1) **salles sur la carte** : `rooms.latitude/longitude` (révision `0004_room_coords`, idempotente), `POST /dcim/rooms` hérite des coords du site, `PUT /dcim/rooms/{id}` (nouveau) pour les déplacer ; pictogramme ambre `L.divIcon` via `run_method(':setIcon', "L.divIcon({...})")` (le préfixe ':' évalue l'arg côté JS — constructeur L.* impossible en JSON) + nom permanent à droite (`room-name-label`). **Tous les markers sont `options={'interactive': False}`** : les clics de layer Leaflet ne se propagent PAS fiablement vers `map-click` (constaté : clic sur le carré divIcon perdu), non-interactif = le clic traverse, le hit-test de proximité Python (`_CLICK_PX`) fait la sélection. (2) **sélection croisée** : clic salle (table ou carte) → `state['selected_room']` + `state['selected']` = site de la salle (les DEUX lignes surlignent), halo sur le point salle ; `_select_site` efface la sélection de salle. (3) **Ctrl+clic = déplacer** : `ui.keyboard` (admin) suit Ctrl (`KeyEventArguments` : `e.key.name`/`e.action.keydown`/`e.modifiers.ctrl` — PAS `e.args` ; `ignore` par défaut = input/select/button/textarea) ; Ctrl+clic pin/salon → `state['moving']` + notify + curseur `move` togglé par `ui.run_javascript` sur **`document.body` (classe `dcim-map-moving`)** — la classe vit sur le BODY, indestructible par les patches Vue ; un TOAST PERSISTANT « Déplacement de X » (`notify_ongoing` avec **id FIXE `dcim-move-toast`**) reste affiché PENDANT TOUT le move : dismiss au dépôt (réussi OU échoué), à Échap, et **à chaque changement d'URL** — les toasts vivent sur <body> et SURVIVENT à la navigation SPA, or `with_base_layout` ne rejoue PAS à la navigation (toutes les pages sont des `ui.sub_pages` du MÊME `@ui.page('/')` : le layout n'est construit qu'UNE FOIS par chargement navigateur) ; le bon hook = `context.client.sub_pages_router.on_path_changed(...)` enregistré dans `root()` (main.py) — il se déclenche à CHAQUE navigation sub-page (l'id fixe `dcim-move-toast` permet le dismiss sans handle Python puisque le state de la page est perdu) ; `notify_ongoing` accepte un `toast_id` optionnel et splice title/message en LITTÉRAUX JS (repr — un nom avec guillemets cassait le template literal). Le toast de move s'affiche en HAUT CENTRÉ (`position='top'`) avec le fond AMBRE plein (`type='warning'` → classe `toast-solid-warning` : même couleur que les pastilles de salles déplaçables). l'OBJET déplacé échange AUSSI son icône contre une variante à 4 flèches (`_icon_for(kind, moving)`, 4 divIcons SVG : site = GLOBE bleu (disque + méridien/parallèles blancs, 30×30 ancre centre — v7.59.4), salle = PASTILLE MAISON ambre (v7.63 : rect arrondi rx7 28×28 avec maison blanche, **ancre CENTRE [14,14]** — l'ancienne épingle 30×40 ancrée par la POINTE est remplacée, la pastille centrée s'inscrit dans le halo de sélection ; dérivés automatiques : `_ROOM_LABEL_ICON` 14×14 pour la table arborescente, variante de déplacement à 4 flèches avec MINI-MAISON centrale (`_ARROWS_ONLY + _MOVE_HOME`, remplace l'ancien point) — pastille flèches avec GLYPHE CENTRAL PAR TYPE (mini-globe pour site, mini-maison pour salle)). Les MÊMES pictos préfixent les libellés de la page (« N site(s) » / « Salles de X ») en mini-SVG inline (`_SITE_LABEL_ICON`/`_ROOM_LABEL_ICON`, dérivés par remplacement width/height — le viewBox met à l'échelle), `className: ''` pour tuer le fond blanc par défaut de `.leaflet-div-icon`, marqueurs suivis dans `state['site_markers'/'room_markers']`, restauration par `_restore_moved_icon` à l'annulation ou l'échec du PUT, re-rendu avec la variante flèches si un rebuild arrive pendant un déplacement) — **JAMAIS `m.classes()` : le push d'update élément BLANCHIT les TUILES dans le vrai navigateur** au Ctrl+clic, 3e incident de la famille props-push : hauteur, tooltips, tuiles ; le composant leaflet de NiceGUI ne tolère AUCUN update d'élément à chaud). **Le résultat de recherche est ÉPINGLÉ** : circleMarker rose `#e11d48` (`interactive: false`, `_search_marker`, redessiné au rebuild via `state['search_loc']`), zoom selon le TYPE du lieu (`_geocode_hit` : hit Nominatim complet — ville→12, village/quartier→14, adresse→17 ; le flyTo seul laissait l'utilisateur sans repère visuel). **Pas de globe répété (v7.59.2)** : `ui.leaflet(options={'minZoom': 3, 'maxBounds': [[-85,-180],[85,180]], 'maxBoundsViscosity': 1.0})` — sans minZoom/maxBounds, Leaflet RÉPÈTE le monde horizontalement aux zooms extrêmes (plusieurs copies du globe côte à côte) et les tuiles OSM se rendent au-delà de ±180°. **Règles DCIM inline (v7.61.1)** : le bandeau gris persistait chez l'utilisateur car `global-css.css` est servi par le CACHE du service worker — un CSS périmé continuait d'afficher le gris malgré les correctifs. Les règles kill-gris + bandes de sélection (td-level) sont injectées **INLINE dans la page** (`_DCIM_TABLE_STYLE` via `ui.add_head_html` dans `content()`) : elles voyagent par le websocket à CHAQUE build de page, immunisées contre tout cache. **Racines définitives trouvées en v7.61.2 (mesurées)** : (1) le head partagé NiceGUI n'est PAS idempotent — `with_base_layout` appelait `_add_global_css(shared=True)` à CHAQUE build de page, la feuille était chargée JUSQU'À 10 FOIS (chaque règle se combattait elle-même) : garde `_SHARED_HEAD_ADDED` dans `main.py` (un seul `<link>` par chargement navigateur) + garde `_icons_added` pour icons.css/_LOGOUT_WATCHER_JS ; (2) `.classes('dcim-table')` sur `ui.table` pose la classe sur le CONTENEUR div, PAS sur le `<table class="q-table">` interne — `table.q-table.dcim-table ...` ne matchait JAMAIS et `:not(.dcim-table)` n'excluait RIEN : les seuls sélecteurs fiables sont `table.q-table:not(.dcim-table *)` (exclusion par ancêtre, dans global-css.css) et `.dcim-table table.q-table ...` (descendant, dans le style inline). Après ces deux fixes, un simple F5 suffit (le CSS partagé dédupliqué + le style inline par websocket). ⚠ v7.65 : si un F5 ne suffit PAS et que SEUL Ctrl+Shift+R change l'affichage (barre grise/poignée qui reviennent au logout/login) = service worker qui sert un asset périmé — cause racine et diagnostic en §4 (entrées clavetées par pathname, `CACHE` bumpé). **Le bandeau gris horizontal AU-DESSUS de la carte sur les captures = le bandeau DEBUG `UI_DEBUG=1` (diagnostic), pas un bug** — l'éteindre : retirer `UI_DEBUG=1` de l'environnement. **Le gris de survol venait des règles de l'app elle-même (v7.60.4, racine du bug)** : `global-css.css` définit `.data-table tbody tr:hover td` et `table.q-table tbody tr:hover td` → `var(--faint)` — le gris est peint **SUR LES CELLULES (td)**, donc au-dessus de toute teinte posée sur la LIGNE (tr) : les bandes de sélection tr-level étaient structurellement masquées. Fix définitif : la sélection se peint **AU NIVEAU td** (`table.q-table.dcim-table tbody tr:has(td .site-sel-flag) td` + `:hover`, `!important`, rgba 0.20/0.22) et le kill du gris vise aussi les td — même niveau, spécificité maximale, rien ne peut recouvrir. La barre d'accent reste sur le tr. **Table des salles TOUJOURS présente + zéro gris au survol (v7.60.3)** : la table des salles ne disparaît plus — sans site sélectionné elle est simplement VIDE (en-têtes NOM/TYPE/BAIES, 0 lignes, hauteur quasi stable → le clampage de scroll à la désélection se réduit à la hauteur des lignes retirées). **PAS de bande grise au survol sur les tables DCIM** (`dcim-table` sur les 2 tables + règle `tbody tr:hover { background: none !important }` sur tr/td) : la couleur de sélection est la SEULE bande visible, survol compris — le gris `:hover` de Quasar masquait encore le bandeau dans le navigateur réel malgré les règles `:hover` colorées de v7.60.2. **Scroll perdu au select/deselect + hover masquant la sélection (v7.60.2)** : (1) les refreshables vident leur conteneur UNE FRAME pendant le refresh fire-and-forget → la page rétrécit transitoirement → le navigateur CLAMPE scrollTop → position perdue à chaque sélection. Fix `_keep_scroll()` : boucle rAF (~110 frames) qui ré-affirme `document.scrollingElement.scrollTop` capturé avant le refresh, appelée dans `_select_site/_deselect_site/_select_room` AVANT les refresh. Le clamp résiduel en bas de page est NATUREL (la table des salles disparaît réellement à la désélection — la position n'existe plus). (2) la bande de sélection garde sa couleur AU SURVOL : le surlignage gris `:hover` de Quasar couvrait la teinte → les règles `:has(td .site-sel-flag):hover` ET `:has(td .room-sel-flag):hover` ré-appliquent la couleur avec `!important` + barre d'accent gauche 3 px (`box-shadow: inset`) — la sélection est lisible même sous la souris. **Clic droit contextuel + UI sites épurée (v7.60.1)** : le clic sur une ligne de site TOGGLE la sélection (re-clic sur la ligne sélectionnée = déselection ; une ligne site surlignée via une salle est d'abord re-sélectionnée). Le clic droit sur la carte : site sélectionné → DIALOG SALLE pour ce site (coords du clic préremplies, `_room_dialog(coords=)`) ; sans sélection → dialog SITE. Le hint au-dessus de la carte est un refreshable `_map_hint()` rafraîchi par `_select_site/_deselect_site` (`add_hint` / `add_hint_room` avec le nom du site). **Le CODE des sites a DISPARU PARTOUT (v7.64, révision `0006_drop_site_code`)** : colonne supprimée de la table `sites` (migration idempotente batch_alter_table, drop si présente), du modèle SQLAlchemy, des DTOs `SiteCreate/Update/Out`, du payload du dialog et du seed (le seed réutilise le site par NOM). Dialog site = Nom + Adresse seuls (les coords du clic droit restent la semence), pas de colonne Code dans la table, le libellé de zone sur la carte affiche le NOM du site. **Le site n'est PAS physique (v7.60)** : un site n'a ni position ni épingle — seules les SALLES sont physiques. La carte dessine : les épingles de salles (seules cliquables/déplaçables), leurs CLUSTERS (le clustering porte maintenant sur les salles), et pour chaque site un CERCLE DE ZONE PERMANENT (`L.circle`, rayon en MÈTRES — centroïde + distance haversine max des salles + 14 m via `_site_zone`/`_dist_m` — insensible au zoom, contrairement aux cercles en px), pointillé bleu, non interactif, code du site au centre. `_select_site` vole sur la VUE DE ZONE (`_zone_view` : plus grand zoom où toutes les salles tiennent en ~170 px) ; plus de halo de site ; le hit-test/clustering/solo-zoom ne portent plus que sur les salles. Les coords `sites.lat/lon` restent en base uniquement comme POINT DE SEMENCE du clic droit Add Site et position par défaut des nouvelles salles. Un site sans salle placée n'apparaît pas sur la carte. **Ctrl+Z annule les déplacements (v7.59.1)** : `_start_move` capture les coords STOCKÉES (`'prev'`), chaque dépôt réussi pousse une entrée sur `state['undo_stack']`, Ctrl+Z (`ui.keyboard`, `e.key.name == 'z'` + `e.modifiers.ctrl`) la pop et re-PUT — pile multi-niveaux, une pression par déplacement ; toast `move_undone`/`nothing_undo`. Libellé de site désormais À CÔTÉ de l'épingle (direction 'right' + offset (16,-18), même style que les salles). **le déplacement COMMENCE et TERMINE par Ctrl+clic** : un clic simple pendant un déplacement en attente est IGNORÉ (l'utilisateur peut paner/sélectionner librement ; seul un Ctrl+clic dépose — v7.58.1, le clic simple déposait jadis à l'endroit du pan, perdant le mode) ; Échap/dépôt retire la classe. (4) **zoom solo** : `_solo_zoom(loc)` = plus petit zoom où le point est à > `_CLUSTER_PX` de tout autre site (la sélection ne doit JAMAIS atterrir en mode groupé). (5) **clic droit instantané** : la popup s'ouvre avec les coords immédiatement, l'adresse reverse-géocodée remplit le champ en tâche de fond (`reverse=(lat,lon)` → `_fill_address`, champ en `props('loading')` retiré par `remove_props`). (6) **fixes UI** : combos `[object Object]` de racks (filtres site/room) et devices (filtres status/owner) — toujours un dict `{clé: label}`, JAMAIS une liste de dicts ; boutons Add des modèles : plus de `flat` (noir sur noir) ; clés `dcim.cat.*` créées (elles manquaient, `t()` renvoyait la clé brute). **Handlers delete (v7.53, bug « delete ne fait rien »)** : les `_delete_*` lançaient `_run()` — une coroutine JAMAIS attendue (RuntimeWarning « was never awaited » dans les logs, aucun effet) : le handler doit être `async def` passé DIRECTEMENT à `table.on(...)` (NiceGUI await les handlers async), le confirm dialog créé `with _dialog_scope()` (ancre stable) pour survivre à un refresh pendant la confirmation ; `_delete_model` est une FACTORY (un handler par table, kind en closure).
- **Template EditDialog (v7.53)** : `components/edit_dialog.py` — TOUT dialog d'édition doit l'utiliser : `card` + `card-title` (+description optionnelle), un `dlg.field(label)` par champ (le libellé AU-DESSUS du contrôle avec `field-label`, comme /settings et /account), footer `card-footer` avec Cancel (outline) / Save (primary) homogènes. Les 8 dialogs d'édition DCIM sont migrés (site, room, rack add/edit, device, clone, rack-model, device-model) ; les dialogs fichiers/photos (upload managers) gardent leur présentation dédiée.
- **Refreshables : stocker `.refresh`, PAS la fonction (v7.52, bug append infini)** : `refreshers['sites'] = sites_table` + `ref()` par le poll **re-construisait** un bloc entier de table à chaque tick (la liste des sites s'ajoutait à l'infini) — toujours enregistrer `sites_table.refresh`. **Drain zombie SSE (v7.52)** : le `ui.timer(0.5, _drain)` d'un client déconnecté survit jusqu'à la purge NiceGUI (grâce 20 s) et écrase `sse_status` partagé avec ses zéros en alternance avec le drain vivant (diagnostics/strip lisaient seq=0 une fois sur deux après une navigation) — fix : `drain_timer.deactivate()` dans `client.on_disconnect`, `activate()` dans `on_connect` (deactivate/activate, pas cancel : le reconnect transitoire doit pouvoir le réarmer).
- Lecture = `CurrentUser`, écriture = `AdminUser` (la granularité par tenant arrive en phase D/H).
- Chaque écriture DCIM émet `dcim_changed {kind}` (pattern signal SSE, §4) — la page `/dcim` écoute ce compteur (`dcim_refresh_counter`, cf. events_client).
- **Bibliothèque d'images intégrée (v7.52)** : `frontend/app/assets/dcim/` (40 SVG façade/arrière + `library.json`, 20 modèles : Rittal/APC/HPE/Dell racks, PowerEdge, ProLiant, ThinkSystem, Catalyst, Nexus, Arista, NetApp, génériques serveur/switch/storage/patchpanel) — générés par `scripts/gen_dcim_library.py` (relancer après édition de `MODELS`). Servis sous `/assets/dcim/` (static). Auto-match par marque+modèle (`_lib_match`, entrées les plus spécifiques d'abord) ; une photo uploadée (attachment `image_front/rear`) PRIME toujours sur la bibliothèque ; le sélecteur du dialog Photos épingle une image précise (copie en attachment, remplace l'existante).
- Attachments : kinds `quote|po|maintenance|invoice` **et photos** `image_front|image_rear` (pattern pydantic `AttachmentIn.kind`, max 1 par face, servis inline via `/dcim-attachment/{id}?inline=1`).
- Audit : `DCIM_*` dans `AuditAction` (`record()` accepte aussi une string brute).
- Migrations : **une révision Alembic par évolution** (jamais de DDL ad hoc) ; pattern idempotent de `0002_dcim.py` (`create_all(bind, tables=[...])`) pour cohabiter avec la baseline.
