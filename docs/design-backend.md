# Design du backend (FastAPI)

> Document de référence — à maintenir à chaque évolution structurante.
> Dernière mise à jour : v7.97 (instrumentation perf, coffre de mots de passe).

## 1. Vue d'ensemble

Backend **FastAPI + SQLAlchemy 2 async** (asyncpg en prod, aiosqlite pour
les tests), monté par `uvicorn app.main:app`. Il est la **seule source de
vérité** : schéma, règles métier, audit, temps réel et sécurité — le
frontend n'est qu'un client REST.

```
                    ┌── routers (app/api/*) ── SQLAlchemy ──► PostgreSQL
FastAPI (app/main) ─┤
                    ├── events.py : LISTEN infra_events → fanout SSE
                    └── bootstrap : validate_runtime_secrets + alembic upgrade
```

## 2. Layout

```
backend/app/
├── main.py          app factory, CORS, middleware timing, routers
├── bootstrap.py     fail-fast secrets + ensure_schema (alembic au boot)
├── core/            config (Settings/env), db (modèles SQLAlchemy), security
│                    (JWT, dépendances CurrentUser/AdminUser), totp, vault,
│                    geocode, oidc
├── api/             un router par domaine : auth, users, sessions, audit,
│                    jobs, idps, settings, activity, dcim, passwords
├── events.py        SSE : pg_notify → abonnés (seq + ring buffer + replay)
├── services.py      audit (record), sessions, jobs (queue SKIP LOCKED)
└── migrations/      alembic : UNE révision idempotente par évolution
```

Les DTO Pydantic sont **partagés** avec le frontend dans
`shared/src/shared/models` (aucune duplication de contrat), tout comme
l'enum `AuditAction` et les clients HTTP (`shared/client`).

## 3. Schéma de base

Tables : `users` (rôles, OIDC, TOTP), `roles`, `sessions` (par navigateur,
 élévation 2FA), `audit_log`, `jobs`, `identity_providers`,
`activity_events`, `password_entries` (chiffrées), et le DCIM :
`sites`, `rooms`, `rack_models`, `device_models`, `racks`, `devices`,
`attachments`.

Règles de placement et d'intégrité **arbitrées par le backend** : U
1-based bottom-up, refus de débordement (422) et de chevauchement (409),
suppression de baie refusée si équipements rackés (409), suppression de
salle refusée si baies (409), salle sans dimensions = pas de plan.

**Migrations Alembic** : une révision par évolution, pattern idempotent
(inspecter les colonnes existantes / `create_all` sélectif) pour cohabiter
avec la baseline ; `make migration msg=...` → remplir → `make migrate`.

## 4. Sécurité (défense en profondeur)

| Couche | Mécanisme |
|---|---|
| Démarrage | `validate_runtime_secrets` refuse JWT_SECRET faible/défaut (`INSECURE_DEV=1` pour les bacs à sable) |
| Mots de passe | PBKDF2-HMAC-SHA256 260k, initiaux/reset aléatoires par compte |
| Brute-force | 10 échecs/15 min par IP OU username sur `/auth/login`, compteur adossé à l'audit (partagé entre réplicas), **commis avant le raise** |
| Sessions | JWT access 30 min / refresh 12 h **tournant** ; rejeu → révocation totale + audit ; heartbeat 15 s ; révocation au logout/kick |
| 2FA admin | TOTP RFC 6238 (stdlib), élévation par SESSION (`sessions.elevated_until`, TTL 30 min) ; `require_admin` = rôle + élévation, marqueur 403 « Elevation required » ; tout est audité |
| Coffre | Fernet (AES-CBC+HMAC, IV frais par sauvegarde) ; clé de l'env (`VAULT_MASTER_KEY`) ou dérivée du secret JWT — **jamais en base** ; isolation par propriétaire (404 sans fuite d'existence) ; chaque révélation auditée |
| Accès | `CurrentUser`/`AdminUser` (FastAPI Depends) ; lecture = authentifié, écriture = admin (la granularité tenant arrive en phase D) |
| Proxy | X-Forwarded-For honoré seulement depuis `TRUSTED_PROXIES` |

Port API publié sur `127.0.0.1` uniquement ; le frontend proxifie tout
(documents, icônes, logo).

## 5. Audit — intégré à l'API REST (réponse à la question)

L'audit est **100 % backend** : chaque endpoint d'écriture appelle
`record()` (app/services.py) qui insère dans `audit_log` **dans la même
transaction** que la mutation. Le frontend **ne peut ni écrire ni
esquiver** un audit ; son `audit_service.record()` est un no-op conservé
pour compatibilité de template. La consultation passe par REST :
`GET /audit` (+ `/count`, filtres username/action/actions, pagination
serveur) et `DELETE /audit` — tous admin-only (`AdminUser`), affichés dans
l'onglet Audit de /settings. Le journal alimente aussi le brute-force
guard (les `login_failed` comptent).

## 6. Temps réel (SSE)

`notify_event()` émet un `pg_notify` **dans la transaction** de la
mutation (pas de fenêtre perdue) ; `events.py` écoute le canal
`infra_events`, attribue un seq global (séquence Postgres dans la
transaction, fallback compteur local), fanout vers les files des
abonnés (ring buffer 200 pour le replay `Last-Event-ID`, trame `_resync`
si trou). Observabilité : `/system/sse-stats`, `/system/events-log`,
panneau « Realtime Diagnostics ».

## 7. Jobs & workers

Registre `@register`, table `jobs`, queue consommée par des workers
répliquables (`SELECT ... FOR UPDATE SKIP LOCKED`). Le scheduler planifie
les tâches CRON (la facturation mensuelle à venir s'y branchera). Les
collectors (VMware, Proxmox…) seront des modules enregistrés là.

## 8. Coffre de mots de passe (v7.96)

`core/vault.py` : Fernet par entrée, clé maîtresse jamais en base — un
dump complet est indéchiffrable ; rotation de clé → 409 explicite audité.
Endpoints `/passwords` : liste (métadonnées seules, recherche `q` sur
nom/login/description — jamais le secret), création, `/{id}/reveal`
(seul retour du secret, audité), PUT (re-chiffre seulement si mot de
passe fourni), DELETE.

## 9. Instrumentation (v7.97)

Middleware de timing : une ligne INFO par requête (`logger perf`),
WARNING au-delà de 300 ms ; `/events` (flux longue durée) et heartbeats
exclus. Côté frontend, le client HTTP loggue chaque appel (seuil 200 ms).
Voir TO_DO.perfs pour les cibles dérivées des mesures.

## 10. Tests

`backend/tests/` sur SQLite in-process (`INSECURE_DEV=1`) : auth/sécurité
(rotation refresh, rejeu, rate-limit, 2FA/TOTP/élévation), SSE (seq, ring,
replay), DCIM (ZRR, propagation SSE, garde 409), coffre (chiffrement au
repos, isolation, clé erronée), santé, secrets fail-fast, volume
(`test_perf_volume.py`). Les chemins spécifiques Postgres (LISTEN/NOTIFY)
se valident en conditions réelles via la suite E2E navigateur
(`make test-e2e`).
