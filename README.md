# Infrastructures

Monorepo d'une plateforme de pilotage : un **frontend NiceGUI** (basé sur
[nicegui-component-based](https://github.com/frycodelab/nicegui-component-based/)), un **backend FastAPI** qui
exécute, planifie et ordonnance des actions asynchrones, et un **package partagé** qui élimine toute
duplication des modèles de sérialisation.

```
┌─────────────┐   REST + JWT    ┌──────────────────────────┐   SQL    ┌──────────┐
│  Frontend    │ ──────────────► │  Backend API (répliques) │ ───────► │ Postgres │
│  NiceGUI     │ ◄────────────── │  + scheduler CRON (leader│          │ cluster  │
└─────────────┘   SSE           │   election, N standby)   │          └──────────┘
                                └────────────┬─────────────┘
                                     API + JWT │ (claim / result / heartbeat / credentials)
                              ┌──────────────▼───────────────┐
                              │  Workers (package worker/)   │  ← purs clients API, AUCUN
                              │  api_key + CIDR, bail de job │  credential Postgres (D5)
                              └──────────────────────────────┘
```

## Structure

| Dossier | Rôle |
|---|---|
| `shared/` | **Source unique des modèles** : DTOs Pydantic v2 (sérialisation rapide, cœur en Rust), enums, client async (automatisations) et sync (frontend), runtime job (context de credentials + scrubber de logs) |
| `backend/` | API REST FastAPI (ORJSON), users/rôles, JWT access+refresh, suivi des sessions (« qui est connecté »), audit trail, file de jobs en base, **scheduler CRON** (composant central, accès DB), coffre de secrets de jobs, délivrance one-shot des credentials |
| `worker/` | **Worker d'exécution installable** (`python -m app.worker`) : client API pur (aucun driver Postgres), identité propre (api_key + allowlist CIDR), fetch git du commit épinglé, exécution confinée, logs scrubés |
| `frontend/` | NiceGUI (template frycodelab, quasiment intact) dont la couche services est réimplémentée **au-dessus de l'API REST** |

## Démarrage

### Mode minimal (développement) — 4 commandes

```bash
# 1. Prérequis : Docker + (optionnel) uv pour le dev sans Docker
cp .env.example .env

# 2. Mettez de VRAIS secrets dans .env (le backend refuse de démarrer sinon) :
#    JWT_SECRET (≥ 32 chars), STORAGE_SECRET, SEED_ADMIN_PASSWORD
nano .env        # ou vim

# 3. Build + démarrage (Postgres + backend + frontend + scheduler)
make up          # = docker compose --profile keycloak up -d --build
# Worker d'exécution local (profil optionnel, AUCUN accès Postgres) :
docker compose --profile local-worker up -d --build local-worker

# 4. Vérifier que tout est sain
make ps          # tous les services doivent passer "healthy"
curl localhost:8000/health    # {"status":"ok","database":"ok"}
```

- Frontend : http://localhost:8080 — **admin / <votre SEED_ADMIN_PASSWORD>**
  (changement de mot de passe forcé au 1er login)
- API : http://localhost:8000/docs (OpenAPI)
- Premier login Keycloak optionnel : profil déjà inclus dans `make up`.

**En cas de problème** : `make logs` (logs temps réel), `make restart`,
`make rebuild` (rebuild complet). La CI locale se lance avec `make test`
(voir « Tests » plus bas).

### Développement local sans Docker (uv)

```bash
uv sync                                # dans shared/, backend/, frontend/, worker/ (installe shared en éditable)
uv run uvicorn app.main:app --reload   # backend, http://localhost:8000   (depuis backend/)
make dev-scheduler                     # scheduler CRON (composant central, accès DB)
make dev-worker                        # worker d'exécution — client API PUR, sans credential DB
                                       # (depuis worker/ : BACKEND_URL + WORKER_NAME + WORKER_API_KEY requis)
BACKEND_URL=http://localhost:8000 uv run python main.py   # frontend (depuis frontend/app)
```

Ou via le Makefile : `make dev-backend`, `make dev-worker`, `make dev-scheduler`, `make dev-frontend`.
Le worker se déclare côté backend (page admin « Workers », clé API affichée une seule fois) puis
lit `WORKER_API_KEY` dans son environnement — voir `docs/ops-deploy-workers.md`.

Sans Docker, le backend retombe sur SQLite (`DATABASE_URL` non définie) — pratique pour débugger.
Le backend refuse de démarrer avec un `JWT_SECRET` faible/par défaut : en local, exportez un
secret quelconque (≥ 32 caractères) ou `INSECURE_DEV=1` pour un bac à sable jetable.

### Déploiement scalé sur Docker Swarm (production)

L'architecture (stateless partout, DB unique) est conçue pour le scale-out. Le fichier
`docker-stack.yaml` décrit la stack production : **Traefik** (TLS auto + sticky sessions
pour les websockets NiceGUI) devant **2 frontends**, **3 backends**, **N workers**
(image dédiée `infra-worker`, purs clients API), **N schedulers** (un seul actif :
leader election par advisory lock Postgres, bascule automatique < 1 min),
**1 Postgres** épinglé sur un nœud dédié.

```bash
# 0. Prérequis : un cluster Swarm (docker swarm init sur le manager — un seul
#    nœud suffit pour tester), un registre d'images accessible, un DNS pointé.

# 1. Secrets : .env avec JWT_SECRET, STORAGE_SECRET, SEED_ADMIN_PASSWORD,
#    DB_PASSWORD, DOMAIN, ACME_EMAIL (email Let's Encrypt).

# 2. Build & push des images (chaque nœud doit pouvoir les puller) :
docker buildx build --push -t $REG/infra-backend:TAG -f backend/Dockerfile .
docker buildx build --push -t $REG/infra-frontend:TAG -f frontend/Dockerfile .

# 3. Étiquetez le nœud qui portera la base :
docker node update --label-add db=true <nom-du-nœud>

# 4. Déploiement (rolling update start-first, rollback auto en cas d'échec) :
export REG=... TAG=... DOMAIN=...
make swarm-init        # une fois par cluster
make swarm-deploy      # = docker stack deploy -c docker-stack.yaml infrastructures

# 5. Vérification & scaling à chaud :
make swarm-ps                          # état des réplicas
make swarm-scale BACKEND=5 WORKER=8    # scale sans interruption
```

**À lire avant de scaler** :
- Le **frontend** exige des **sticky sessions** (déjà configurées dans le stack via
  Traefik `loadbalancer.sticky.cookie`) : un websocket NiceGUI doit retomber sur la
  même réplique. Pour partager les storages entre répliques, décommentez
  `NICEGUI_REDIS_URL` dans `.env` et ajoutez un service Redis.
- Le **backend** se scale librement (stateless, JWT + sessions en base, séquence
  d'événements SSE globale via Postgres). Le **scheduler** scale en N réplicas mais
  un seul est actif (advisory lock Postgres au boot de chaque tick : kill du leader →
  un standby prend le relais, aucun job doublement enfilé). Les **workers** scalent
  horizontalement sans état : ils réclament les jobs via `POST /jobs/claim`
  (`SELECT … FOR UPDATE SKIP LOCKED` exécuté côté backend).
- **Postgres** n'est pas un service scalable : 1 instance épinglée + sauvegardes,
  ou une instance managée (`DATABASE_URL` pointe dessus). Pour la HA données
  (réplication synchrone + failover auto + PgBouncer), voir `docs/ops-ha-data.md`.
- TLS est terminé par Traefik (ACME). Le trafic central ↔ workers doit être chiffré :
  réseau overlay chiffré (`docker network create -d overlay --opt encrypted`) ou mTLS
  avec un certificat client par worker — voir `docs/ops-mtls-workers.md`.
- Filtrage egress des workers (API centrale + dépôts git + cibles légitimes des jobs
  uniquement) : voir `docs/ops-egress-logs.md`.

## Authentification : une seule pour tous

Le backend est l'unique source de vérité (users, rôles admin/operator/user, mots de passe PBKDF2).

### Fournisseurs d'identité externes (OIDC / Keycloak)

Des sources d'authentification externes cohabitent avec les comptes locaux :

- **Page admin « Providers »** (sidebar) : créer/modifier/activer/désactiver/supprimer un
  fournisseur OIDC (issuer URL, client ID, secret — jamais renvoyé par l'API), rôle par défaut
  des utilisateurs auto-provisionnés, et bouton « verify » qui teste le document de découverte.
- **Login** : la page affiche un bouton « Sign in with … » par fournisseur activé. Le flux
  authorization-code (state signé anti-CSRF) se joue **entièrement côté backend** : échange du
  code, vérification de l'ID token via le JWKS, provisioning JIT optionnel, puis retour de la
  même paire JWT qu'un login local. Sessions, heartbeat, kick et audit restent identiques.
- Comptes fédérés : `users.auth_provider = 'oidc'`, sans mot de passe local — le login local
  les refuse (`401`) sans révéler leur existence.
- `docker compose --profile keycloak up` lance un Keycloak optionnel (port 8081) pour tester.
  À déclarer chez le client : redirect_uri `http://localhost:8080/auth/oidc/callback`
  (ajustable via `OIDC_REDIRECT_BASE_URL`).

### Jobs : soumission et suivi

- **Page « Submit job »** (`/jobs/new`) : type de job (ex. `demo.sleep`), paramètres JSON,
  priorité (0 = traité en premier) → `POST /jobs` (`202 Accepted`), exécution asynchrone par les workers.
- **Page « Jobs »** (`/jobs`) : liste rafraîchie en temps réel (SSE), filtres par état
  (queued / running / succeeded / failed / cancelled) avec compteurs, annulation d'un job
  en file ou en cours (révoque aussi le token de job — le worker apprend l'annulation au
  prochain heartbeat, en pull), résultat/erreur affichés, **log complet scrubé** consultable
  en admin (bouton sur chaque job ayant produit un log, élévation 2FA requise).
- **Pages admin « Workers », « Job secrets », « Git sources »** : flotte des workers
  (état online/déconnecté, bail des jobs), coffre de secrets de jobs + matrice des liaisons
  type de job → secrets (le périmètre de délivrance), sources git par type de job
  (commit épinglé au dispatch, clé de déploiement = secret de job).

### Sessions connectées, par utilisateur

La page « Sessions » regroupe les sessions actives **par utilisateur** (compteur par user,
filtre par user au clic) : navigateurs web, clients OIDC et automatisations, avec IP, client,
dernier heartbeat et possibilité de révoquer (kick).

- **Le frontend s'authentifie comme n'importe quel client** : la page de login appelle `POST /auth/login`
  et stocke la paire JWT (access 30 min / refresh 12 h) dans `app.storage.user`.
- **Les automatisations externes** utilisent le même endpoint, via `shared.client.AsyncClient` :

```python
from shared.client import AsyncClient

async with AsyncClient("http://localhost:8000") as client:
    await client.login("robot", "secret")          # X-Client-Label: automation
    job = await client.submit_job("demo.sleep", {"seconds": 2})
    job = await client.wait_for_job(job.id)
```

- **Suivi des sessions** : chaque login crée une ligne `sessions` (IP, user-agent, client, heartbeat).
  Les clients web envoient un heartbeat toutes les 60 s ; la page *Sessions* (sidebar) liste qui est
  connecté et permet de révoquer une session (kick).

## Modèles partagés (zéro duplication)

`shared/src/shared/models` définit les DTOs une seule fois. Le backend les utilise comme
`response_model` (sérialisation ORJSON), le frontend les désérialise via les clients.
Modifier un champ = une seule modification, les deux projets voient le changement
(installation éditable en dev, bump de version en prod).

## Jobs / actions

- `POST /jobs` → 202 + job créé `queued` ; priorité, params JSON, `created_by`. Si le type de
  job a une **source git**, le scheduler épingle le commit (`commit_hash` sur le job) au moment
  du dispatch.
- **Claim côté backend** : les workers appellent `POST /jobs/claim` — le
  `SELECT … FOR UPDATE SKIP LOCKED` s'exécute **dans l'endpoint** (D5 : le worker n'a aucun
  credential Postgres). La réponse embarque un **JWT de job** signé (`typ: "job"`, clé dédiée
  `JOB_TOKEN_SECRET`) : `job_id`, `worker_id`, `secrets_scope`, `exp` (durée max du type de
  job), `jti` unique anti-replay. Le bail du job (`lease_expires_at`, défaut 5 min) est posé au
  claim et rafraîchi par chaque heartbeat.
- Les **workers** (`worker/`, `python -m app.worker`) bouclent : login (`POST /auth/worker-login`,
  api_key + IP dans l'allowlist CIDR) → claim → exécution → `POST /jobs/{id}/result` →
  heartbeat toutes les 30 s (`POST /workers/heartbeat`, pull de l'annulation coopérative).
  Les handlers in-process de référence (`demo.sleep`, `maintenance.cleanup_sessions`) restent
  côté backend pour les types sans source git.
- Le **scheduler** (`python -m app.scheduler`, composant central avec accès DB) enfile les jobs
  des `schedules` (CRON) avec politique de rattrapage après panne (`missed_policy` =
  `catch_up` / `skip` / `alert`, défaut `alert`), épingle les commits, balaie les baux expirés
  (job `failed` raison `lease_expired` + alerte, **pas de re-queue automatique**) et les
  workers silencieux.

## Central d'exécution sécurisé (jobs scheduling)

Voir `TO_DO.jobs_scheduling` (décisions D1–D12 actées) et `docs/` pour l'exploitation.
Principe : **les secrets ne vivent plus sur les workers** — ils sont délivrés une seule fois,
à un worker identifié, pour un job précis, et jamais persistés côté worker.

```
scheduler (leader) ──épingle commit──► job (commit_hash) ──► file Postgres ◄── claim ── worker
                                                                    │                     │
                              POST /jobs/{id}/credentials ◄── JWT de job (jti one-shot) ──┘
                              → secrets du scope UNIQUEMENT, en mémoire, puis consommé
```

- **Coffre de secrets de job** (`job_secrets`, Fernet, `VAULT_MASTER_KEY`) : domaine séparé du
  coffre personnel — **aucun endpoint ne retourne le clair à un humain** (P6 : on remplace, on ne
  consulte pas). Liaison par **type de job** (`job_secret_links`) = périmètre de délivrance (D2).
- **Délivrance** (`POST /jobs/{id}/credentials`) : JWT de job obligatoire (un token worker ne
  suffit pas), `job_id` du token = URL (cross-job → 403 + audit), jti actif/non consommé,
  IP dans le CIDR du worker, tenant cohérent. Une seule réponse avec tout le scope, puis jti
  consommé (`redelivery_window` = 0 par défaut, D3). Toute délivrance est auditée
  (`secret_delivered`), tout refus aussi (`secret_delivery_denied`). Le scope `system:scheduler`
  (credential git du scheduler) est **refusé** aux workers.
- **Sources git** (`job_sources`) : le worker fetch **par SHA uniquement** (jamais la branche
  mobile), vérifie hash fetché == hash épinglé (sinon abandon + audit `source_mismatch`),
  exige un **lockfile complet** (`requirements.txt` épinglé `==` ou `uv.lock` — job sans
  lockfile refusé, D9), installe dans un venv jetable, exécute confiné (rlimits, wall-clock
  borné par l'`exp` du JWT de job — l'horloge du central fait foi, P3), puis détruit tout.
  La deploy key transite par la délivrance one-shot : **rien de persistant sur le disque du
  worker**.
- **Logs** : stdout/stderr capturés en mémoire (cap 10 Mo, troncature explicite), **scrubbés en
  bloc** à la fin (substitution exacte de chaque valeur de secret du scope →
  `[REDACTED:nom]`, puis patterns génériques `password=`, `Bearer `, clés PEM, URLs
  `user:pass@`…), persistés nettoyés dans Postgres (`job_logs`, rétention 30 j, purge par la
  maintenance nocturne). Chaque match génère un audit `log_redacted`. Le résultat/erreur persisté
  en base passe par le même scrub. **Convention** : les scripts de job ne loggent jamais de
  credentials (voir `docs/ops-egress-logs.md`).
- **Alertes** : module `app/notifications` (D11) — une alerte = événement SSE + ligne d'audit
  + page « Workers » ; canaux extensibles (ajout d'un canal = une classe).
- **Modes dégradés** (testés, cf. `docs/ops-ha-data.md`) : job en cours pendant une panne du
  central → il se termine et remonte son résultat au retour (aucun appel runtime bloquant, P5) ;
  jobs en file → préservés dans Postgres, politique `missed_policy` au redémarrage. Tier 0
  (exceptions explicites, secrets scellés localement systemd-creds/TPM2) : `docs/ops-tier0.md`.
- **RTO** : kill du scheduler actif → bascule < 1 min sans doublon ; panne totale du central →
  les jobs en file reprennent au retour selon `missed_policy`, les jobs en cours se terminent
  chez les workers. Mesures à consigner : voir `docs/ops-ha-data.md`.

## Sécurité

Ce que la plateforme implémente aujourd'hui :

- **Mots de passe** : PBKDF2-HMAC-SHA256 (260 000 itérations, sel aléatoire) ; les mots de passe
  initiaux et de reset sont **aléatoires et uniques par compte** (affichés une seule fois à l'admin,
  changement forcé à la première connexion) — plus aucun mot de passe partagé par défaut.
- **Anti brute-force backend** : `POST /auth/login` refuse (429) après 10 échecs en 15 min,
  comptés par IP **ou** par nom d'utilisateur. Le compteur est adossé à la table d'audit
  (`login_failed`) : partagé entre toutes les répliques du backend et persistant aux redémarrages.
  Le port API n'est publié que sur `127.0.0.1` — le navigateur ne doit jamais joindre le backend
  en direct, le frontend proxifie tout.
- **2FA admin (TOTP) à élévation temporisée** : les comptes admin peuvent activer une
  double authentification TOTP (n'importe quelle app d'authentification, secret affiché
  une seule fois sur /account). Une fois activée, chaque navigateur doit présenter un
  code pour **débloquer les actions admin** : le « super-pouvoir » dure 30 min
  (`ELEVATION_TTL_MINUTES`), se voit en une jauge fine en haut de chaque page, et meurt
  avec la session (logout, kick, désactivation de la 2FA). Toutes les tentatives sont
  auditées.
- **Coffre de mots de passe chiffré au repos** : chaque entrée (nom, identifiant,
  description, mot de passe) est stockée sous forme de token Fernet (AES-CBC + HMAC,
  IV frais à chaque sauvegarde) ; la clé maîtresse vient de l'environnement
  (`VAULT_MASTER_KEY`) ou est dérivée du secret JWT — elle ne vit JAMAIS dans la
  base, un dump complet est indéchiffrable. Les entrées sont strictement
  personnelles (404 sans fuite d'existence), seule la révélation explicite
  retourne le secret — et chaque révélation est auditée. Génération locale de
  mots de passe robustes (20 caractères, 4 classes) à la création.
- **JWT** : access 30 min / refresh 12 h. **Rotation des refresh tokens** avec détection de
  réutilisation : chaque refresh n'invalide plus seulement l'ancien token — un rejein d'un token
  déjà consommé révoque immédiatement toute la session (audit `refresh_reused`, kick SSE).
- **Secrets** : refus de démarrer avec un `JWT_SECRET` **ou un `JOB_TOKEN_SECRET`**
  faible/par défaut (< 32 caractères ou valeur connue) — les JWT de job sont signés par une clé
  **dédiée**, distincte des tokens humains/worker (confusion de typologie impossible).
  Opt-out local uniquement via `INSECURE_DEV=1`.
- **Workers** : identité propre — api_key hashée en PBKDF2 (affichée une seule fois à la
  création, jamais ré-affichable), login `POST /auth/worker-login` vérifiant **l'IP source
  contre l'allowlist CIDR** du worker (ré-vérifiée au claim et à la délivrance des secrets),
  rate-limit audit-backed comme le login humain, JWT worker court (15 min, `typ: "worker"`).
  Le worker n'a **aucun credential Postgres** (D5) : claim/résultat/heartbeat/credentials passent
  tous par l'API authentifiée. Bail des jobs (`lease_expires_at`) rafraîchi au heartbeat ;
  expiration → job `failed` (`lease_expired`) + alerte, sans re-queue.
- **Délivrance one-shot des secrets de job** : JWT de job (`typ: "job"`, `JOB_TOKEN_SECRET`,
  `jti` anti-replay en base) ; cross-job → 403 + audit ; rejeu du jti → refus ; annulation du
  job ou révocation du worker → jti révoqué. Les logs/résultats de job sont **scrubbés**
  (valeurs exactes du scope → `[REDACTED:…]`, audit `log_redacted` à chaque match) avant
  persistance — le brut n'existe qu'en mémoire du worker. **Convention scripts** :
  jamais de credentials dans les logs des scripts de job — `docs/job-script-conventions.md`.
- **Session navigateur** : cookie signé httpOnly SameSite=Lax ; le timeout d'inactivité (30 min)
  est alimenté par le heartbeat (une SPA n'émet pas de requêtes HTTP) ; cap absolu 12 h.
- **Sessions backend** : heartbeat toutes les 15 s, « connecté » = heartbeat < 3 min ; les
  sessions zombies (navigateur fermé sans logout) sont visibles et filtrables dans l'onglet
  Sessions jusqu'au job de maintenance nocturne.
- **Audit trail** : logins, échecs de login, refresh rejeu, resets, CRUD — consultable côté admin.

Reste volontairement non couvert (voir plus bas « ce qu'il reste à faire ») :

- **CSP (Content-Security-Policy)** : un en-tête CSP strict casserait l'UI NiceGUI/Quasar telle
  qu'elle est générée aujourd'hui. NiceGUI n'expose pas de hook pour injecter des *nonces* dans
  le HTML qu'il produit (scripts inline partout, `eval` côté client, websocket, polices), donc
  une policy utilisable serait de la forme
  `default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'`
  — mieux que rien (elle bloque les sources externes) mais sans la garantie anti-XSS d'une CSP
  par nonces. Recommandation : la poser sur le reverse-proxy de production une fois qu'il
  existe, et la durcir à mesure que NiceGUI (issue ouverte côté framework) permettra les nonces.
- **TLS inter-services** : aujourd'hui tout est HTTP à l'intérieur du réseau Docker (frontend →
  backend → Postgres). Sur un hôte unique, le trafic ne quitte pas le kernel ; en scale-out
  multi-hôtes, chiffrez le réseau overlay (Swarm/K8s) ou mettez du mTLS entre services —
  sinon les JWT transitent en clair entre machines. Devant le frontend, un HTTPS terminating
  (nginx/Caddy/Traefik) est indispensable dès que l'application quitte localhost.

## Ce qu'il reste à faire (volontairement hors squelette)

- isolation multi-clients (tenant/organisation) — prochaine étape planifiée (les nouvelles
  tables workers/secrets/sources embarquent déjà `tenant_id` nullable, D6) ;
- load-balancer / k8s (HPA) ; PgBouncer + réplication Postgres documentés dans `docs/ops-ha-data.md` ;
- CSP sur le reverse-proxy de production (voir ci-dessus) ;
- réseau inter-services chiffré pour le scale-out multi-hôtes (voir ci-dessus et
  `docs/ops-mtls-workers.md`).

## Ce qui est désormais couvert

- temps réel SSE (LISTEN/NOTIFY → fanout → `/events`, replay `Last-Event-ID`,
  watchdog client, **séquence d'événements globale multi-réplicas via Postgres**) ;
- rate limiting du login backend (audit-backed, multi-répliques) ;
- rotation des refresh tokens avec détection de rejeu ;
- mots de passe initiaux/reset aléatoires et uniques ;
- refus de boot avec secrets faibles (JWT **et** mot de passe admin seedé) ;
- **migrations Alembic versionnées** (baseline 0001, appliquées au boot sous
  advisory lock — plus de DDL ad hoc) ;
- **avatars hors payloads** (UserOut = flag + version, route dédiée
  `GET /users/{id}/avatar` accès-contrôlée) + **pagination de `/users`** ;
- **/health qui vérifie la base** (503 si KO) + healthchecks compose backend/frontend ;
- **X-Forwarded-For honoré uniquement derrière un proxy de confiance**
  (`TRUSTED_PROXIES`, défaut : ranges privés) ;
- **CI GitHub Actions** (compileall + i18n + ruff + pytest à chaque push/PR).

### Montée en charge du frontend

Au-delà d'une réplique frontend, les storages NiceGUI (sessions navigateur) doivent être
**partagés** — par défaut ils vivent dans des fichiers locaux par process :

```yaml
# docker-compose.yaml, service frontend
environment:
  NICEGUI_REDIS_URL: redis://redis:6379    # storages partagés via Redis
```

Et gardez des **sticky sessions** au load-balancer : un client websocket NiceGUI doit retomber
sur la même réplique. (Le backend, lui, est stateless : JWT + sessions en base + notifications
`pg_notify`, il se scale librement.)

## Tests

Le même gate que la CI (Gitea Actions, `.gitea/workflows/ci.yml`), jouable en local :

```bash
make test           # tout : backend (pytest) + frontend (compile + i18n)
make test-backend   # backend seulement (SQLite in-process, pas de Docker requis)
make test-frontend  # compileall + check i18n (en/de/fr complets, zéro doublon)
make check          # le gate CI exact (compileall + i18n + pytest)
```

La **régression E2E navigateur** (Playwright, `scripts/e2e/`) se joue contre la stack
docker **démarrée** — elle vérifie ce que les tests unitaires ne voient pas : réplications
SSE dans le DOM, undo Ctrl+Z, dialogues, plan de salle, carte, protections de
suppression, le parcours 2FA complet et le coffre de mots de passe :

```bash
make test-e2e       # toute la suite (mot de passe admin : .env SEED_ADMIN_PASSWORD)
                  # un seul scénario : PW=... uv run --with playwright -- python scripts/e2e/test_rack_dot.py
make test-e2e-smoke # les 3 scénarios critiques seulement (~5 min) — ce que la CI joue à chaque push
make gate           # gate CI complet : check + E2E smoke (stack démarrée)
make gate-full      # check + les 12 scénarios (~30 min)
```

Chaque scénario crée ses propres données (`zz-*`) via l'API et les nettoie : la suite
est rejouable sur une base vivante. Prérequis : 2FA désactivée sur le compte admin
(`test_2fa.py` l'active et la désactive lui-même).

### CI (Gitea Actions + GitHub Actions)

Le workflow `.gitea/workflows/ci.yml` joue deux jobs à chaque push/PR :
`quality` (compileall + i18n + ruff + pytest backend **et** worker, sans
Docker) et `e2e` (stack compose sans Keycloak + Playwright chromium +
suite E2E **complète**). Le workflow `.github/workflows/ci.yml` joue le
même gate `quality` côté GitHub.

**Politique « tout exécuter, aucun arrêt à la première erreur** :
dans le job `quality`, chaque étape a `continue-on-error: true` et un `id`,
et une étape finale « verdict » (`if: always()`) échoue le job si au moins
une étape a échoué (`steps.<id>.outcome == 'failure'`) — un ruff rouge
n'empêche plus de voir le résultat des tests. Côté E2E, `make test-e2e`
aréecute **tous** les scénarios Playwright (boucle agrégée : chaque
scénario est indépendant et se nettoie) et ne rend la main qu'à la fin en
listant les scénarios en échec ; idem pour `make check` localement (tous
les gates tournent, verdict final).

Optionnel : `make install-hooks` installe un hook git `pre-push` qui joue
`make check` avant chaque push (contournable par `git push --no-verify`).

Couverture des tests backend (`backend/tests/`) : flux login/jobs/sessions, IdP OIDC,
**workers (login api_key+CIDR, 429, claim/résultat/heartbeat over API, bail de job,
révocation)**, **coffre de secrets de job (chiffrement au repos, CRUD admin, matrice de
liaisons, jamais de clair exposé)**, **délivrance one-shot (cross-job 403, anti-replay jti,
fenêtre de redélivrance, révocation à l'annulation, scrub des secrets dans résultat/erreur)**,
**logs de jobs (scrub exact + patterns, troncature, droits admin+2FA, audit log_redacted)**,
**scheduler (leader election, missed_policy, épinglage de commit, balayage des baux)**,
**fail-fast secrets** (JWT_SECRET **et** JOB_TOKEN_SECRET), **rotation refresh + détection de
rejeu**, **rate-limit login (429)**, **SSE (seq, ring buffer, replay Last-Event-ID, _resync)**,
**avatars hors payloads + pagination /users**, **/health avec vérification DB**.
Le package `worker/` a sa propre suite (`make test-worker`, `worker/tests/`) : boucle client API
(mock httpx), fetch git du SHA épinglé + mismatch, lockfile, exécution confinée, scrub.
Scénario E2E `scripts/e2e/test_job_secrets.py` : création secret + liaison via l'API, job démo,
vérification de l'audit `secret_delivered` et de l'absence de clair dans l'UI.

Les tests tournent sur SQLite in-process (`INSECURE_DEV=1`) : rapides, sans service
externe. Les chemins spécifiques Postgres (LISTEN/NOTIFY, séquence globale) se valident
en conditions réelles : `make up` puis `docker compose logs backend | grep seq=`.

## Dépendances : versions maîtrisées et reproductibles

**Principe** : le code fixe les versions (`pyproject.toml`), le lock garantit la
reproductibilité totale (arbre de dépendances complet, versions transitives incluses).

- **Backend / workers / shared** : `uv`. Le `backend/uv.lock` est (à être) commité ;
  le `Dockerfile` le copie quand il est présent, et `uv sync` installe alors exactement
  le même arbre à chaque build. Sans lock, uv résout depuis `pyproject.toml` à chaque
  build (marche, mais non reproductible).
- **Frontend** : même layout que le backend — image `python:3.12-slim` + `uv` ; toutes
  les dépendances (NiceGUI inclus, épinglé `==3.18.0`) viennent de
  `frontend/pyproject.toml` + `frontend/uv.lock` (à commiter). Bump de NiceGUI :
  uniquement dans `frontend/pyproject.toml` (pas d'autre endroit).

### Commandes utiles (voir `Makefile`, `make help`)

```bash
make outdated   # upgrades disponibles pour les paquets installés (frontend + backend)
make versions   # versions réellement en place dans les conteneurs
make lock       # (re)génère backend/uv.lock depuis pyproject.toml → à commiter
make upgrade    # uv lock --upgrade : refresh du lock vers les dernières versions compatibles
```

Workflow de montée de version : `make upgrade` (ou bump du pin frontend) →
`docker compose --profile keycloak up -d --build` → tests → commit du lock.
Dependabot couvre le côté sécurité (alertes sur les ranges `pyproject`).
