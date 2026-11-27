# Design du projet complet — Infrastructures (hub DCIM)

> Document de référence — à maintenir à chaque évolution structurante.
> Dernière mise à jour : v7.97.

## 1. Le produit

Une plateforme de **gestion d'infrastructures** pour un opérateur hébergeant
ses propres datacenters ET du colocation (matériel déposé par des clients) :

1. **DCIM (fait)** — sites → salles → baies → équipements, catalogue de
   modèles (clone + photos), plan 2D métrique des salles, carte
   géographique des sites, documents par objet, ownership opérateur/tenant ;
2. **Infrastructures & collecte (à venir)** — décrire des ensembles
   d'objets, y attacher des infos d'accès, collecter via les workers
   (VMware, Proxmox, OpenStack, Harvester, k8s, iDRAC/iLO) ;
3. **Facturation (à venir)** — contrats, lignes, factures générées par le
   scheduler, conso électrique mesurée via iDRAC ;
4. **Multi-tenant (à venir)** — visibilité par tenant des objets découverts,
   arbre organisationnel, certificats ACME, secrets et actions VM avec
   permissions (design validé : shared schema + `tenant_id`, JWT `tid`,
   TenantContext, `platform_admin`).

## 2. La stack

```
┌────────── Navigateur (SPA, PWA) ──────────┐
│  NiceGUI 3.18 : websocket éléments/évts   │
└──────────────┬─────────────────────────────┘
               │ httpx sync (JWT Bearer, auto-refresh)
┌──────────────▼──────────────┐    pg_notify    ┌────────────────┐
│ FastAPI (uvicorn :8000)     │◄──── LISTEN ────│ PostgreSQL 15   │
│ routers · audit · SSE       │                 └────────────────┘
│ auth (JWT, 2FA, coffre)     │        ▲
└──────┬──────────────┬───────┘        │ SELECT…SKIP LOCKED
       │ REST          │ REST           │
┌──────▼─────┐  ┌──────▼─────┐   ┌──────▼─────────┐
│ Workers    │  │ Scheduler  │   │ (Keycloak,     │
│ collectors │  │ CRON/mensuel  │  profil dev)   │
└────────────┘  └────────────┘   └────────────────┘
```

- **Un seul langage applicatif** (Python) des deux côtés ; les contrats
  REST (DTO Pydantic), l'enum d'audit et les clients HTTP vivent dans
  `shared/` — zéro duplication, la CI compile tout.
- **Prod** : docker compose (Postgres ; Keycloak optionnel) ;
  **scalé** : Docker Swarm + Traefik TLS ACME + sticky sessions
  (`NICEGUI_REDIS_URL` requis au-delà d'une réplique frontend),
  backend/workers scalables à chaud, Postgres épinglé.

## 3. Cycle de vie d'une donnée (exemple : déplacer une baie)

```
drag sur le plan (JS client) → PATCH /dcim/racks/{id} (x/y/rotation)
  → validation serveur (bounds, chevauchement → 422/409)
  → UPDATE + audit dcim_rack_updated DANS la transaction
  → pg_notify dcim_changed → fanout SSE (seq global)
  → l'onglet du user (et les autres) bumpent leur compteur → REFETCH REST
  → re-rend par signature (rien ne clignote si inchangé)
```

Principes transverses :
- **le backend arbitre tout** ; le frontend est remplaçable (curl, CLI,
  automatisation = même API, même audit) ;
- **SSE = signaux, REST = données** ;
- **un dump de base ne révèle rien de secret** (coffre chiffré, mots de
  passe hashés, clés dans l'environnement).

## 4. Sécurité, résumé des couches

Fail-fast au boot (secrets) → PBKDF2 + brute-force compté dans l'audit →
JWT à refresh tournant (rejeu = révocation) → sessions par navigateur
(heartbeat, kick) → **2FA admin à élévation temporisée** (TOTP, jauge UI)
→ **coffre Fernet anti-dump** → audit intransactionnel exhaustif (login,
DCIM, 2FA, coffre, révocations). Limites assumées, tracées dans
TO_DO.to_code §2 : pas de CSP (nonces non supportés par NiceGUI), pas de
rate-limit API global, TLS inter-services à faire au scale-out.

## 5. Organisation du code (v7.97)

```
infrastructures/
├── backend/          app/ (api, core, events, migrations), tests/ (60)
├── frontend/         app/ (main, header, core, services, components, views/)
│                     views/dcim/ = orchestrateur + 6 modules section
├── shared/           DTO Pydantic, enums, clients HTTP sync/async
├── scripts/          perf_probe, perf_ui, sse_check, identity_check,
│                     check_i18n, seed…, e2e/ (10 scénarios Playwright)
├── docs/             design-frontend, design-backend, design-overview
├── TO_DO.to_code     backlog consolidé (produit, sécu, tests, dette)
├── TO_DO.perfs       instrumentation + mesures + cibles de perf
├── AGENTS.md         mémoire des décisions et pièges (lire en premier)
└── Makefile          up/rebuild/test/migrate/perf/e2e…
```

Règles d'écriture : changements chirurgicaux, une révision Alembic par
évolution de schéma, i18n en/de/fr complète (check CI), docstrings
anglais, valider par `make check` + `make test-e2e`.

## 6. Stratégie de tests

| Niveau | Quoi | Où |
|---|---|---|
| Unitaires | contrats API, sécurité, crypto, SSE | `make test-backend` (60 tests, SQLite in-process, CI) |
| i18n | 830 clés en/de/fr, zéro doublon | `scripts/check_i18n.py` (CI) |
| E2E navigateur | 10 scénarios : SSE dans le DOM, undo, dialogs, carte, 2FA, coffre | `make test-e2e` (Playwright contre la stack vivante) |
| Perf | p50/p95 par endpoint ; builds de pages ; volume | `make perf`, `make perf-ui`, `test_perf_volume` |
| Acceptation ciblée | identité multi-onglets, SSE live | `make test-identity-ui`, `make test-sse-ui` |

L'E2E est le filet des refactors : il a validé le découpage DCIM et
l'unification des arbres sans aucune régression (10/10).

## 7. Glossaire express

- **Élévation** : super-pouvoir admin temporaire débloqué par un code
  TOTP (par navigateur, 30 min, jauge en haut des pages).
- **Coffre** : mots de passe personnels chiffrés au repos (Fernet,
  anti-dump).
- **Signature (refresh)** : empreinte des données visibles ; égale →
  zéro re-render.
- **Ancre de dialogs** : conteneur stable hors refreshables (le canary
  NiceGUI supprime sinon les popups au premier refresh).
- **Flag de sélection** : div caché dans une cellule, consommé par le
  CSS `tr:has()` pour peindre la ligne sélectionnée.
