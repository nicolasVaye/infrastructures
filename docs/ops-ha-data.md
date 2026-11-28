# Ops — HA du central et des données (chantier 6)

Le central (backend + scheduler + coffre de secrets de job) est le coffre-fort :
sa panne arrête les planifications, sa compromission ouvre tout. **Interdit** :
répondre à une panne par des secrets permanents sur les workers (une panne de
15 min est un incident, un coffre répliqué sur N workers est une compromission
en attente).

## 6.1 HA applicative (livré)

- **Backend** : N réplicas stateless derrière le reverse proxy (JWT + sessions en
  base + séquence SSE globale via Postgres). Aucun changement nécessaire.
- **Scheduler** : N instances de `python -m app.scheduler` ; le leadership est pris
  par tick via `pg_try_advisory_xact_lock` (même pattern que les migrations). Un
  actif, N standby, bascule automatique. Test chaos : tuer le leader → un standby
  enfile au tick suivant (< `SCHEDULER_INTERVAL_SECONDS`, défaut 10 s), aucun job
  doublement enfilé (le claim reste `FOR UPDATE SKIP LOCKED` côté backend).
- **Workers** : pool élastique, zéro état côté central hormis `workers` /
  `worker_heartbeats`.

## 6.2 HA données (procédure opérateur — Patroni + PgBouncer)

Non livré dans le compose de dev (hors périmètre agent) ; à poser en production :

1. **Patroni** (ou équivalent) devant 3 nœuds Postgres, réplication synchrone
   (`synchronous_mode: on`) + failover automatique. `DATABASE_URL` du backend
   pointe vers PgBouncer, jamais directement vers un nœud.
2. **PgBouncer** en pooler `transaction` devant le cluster Patroni (port 6432).
3. Le backend reste inchangé : SQLAlchemy asyncpg via PgBouncer ; les advisory
   locks (migrations, leader election du scheduler) passent en `session` mode
   PgBouncer — à valider lors du premier déploiement Patroni (les advisory locks
   de session survivent au recyclage des connexions ; c'est le mode recommandé
   pour ce cas d'usage).
4. Sauvegardes : `pg_basebackup` + WAL archivés (PITR), test de restauration
   trimestriel.

## 6.3 Réseau (voir aussi `docs/ops-mtls-workers.md` et `docs/ops-egress-logs.md`)

- HTTPS terminating devant le frontend (Traefik ACME dans `docker-stack.yaml`).
- Central ↔ workers : overlay chiffré (`docker network create -d overlay --opt
  encrypted`) ou mTLS, certificat client par worker dont le fingerprint est lié
  au JWT worker (claim dédié) — procédure dans `docs/ops-mtls-workers.md`.
- Boot fail-fast : `VAULT_MASTER_KEY` et `JOB_TOKEN_SECRET` faibles/par défaut →
  refus de démarrer (même logique que `JWT_SECRET`) ; opt-out `INSECURE_DEV=1`.

## 6.4 Modes dégradés (documentés et testés)

- **Job EN COURS pendant une panne du central** : il continue (P5 — aucun appel
  runtime bloquant vers le central pendant l'exécution ; les secrets ont été
  délivrés une seule fois au début), le résultat/log est persisté localement et
  remonté via `POST /jobs/{id}/result` au retour du central.
- **Jobs EN FILE pendant la panne** : préservés dans Postgres. À la reprise,
  politique par schedule (`schedules.missed_policy`) : `catch_up` (rattrape les
  occurrences manquées), `skip` (ignore), `alert` (défaut : alerte SSE + audit,
  aucune occurrence rejouée). Pas de re-queue automatique d'un job interrompu
  (D1) : il reste `failed` avec sa raison, relance manuelle.
- **Bail expiré** (worker mort en plein job) : le tick du scheduler passe le job
  `failed` avec raison `lease_expired` + alerte (SSE + audit + badge page
  Workers). Pas de re-queue (D1).

## 7.5 RTO — à mesurer et consigner

| Scénario | Objectif | Comment mesurer |
|---|---|---|
| Kill du scheduler actif | bascule < 1 min, 0 job en double | `docker stop`/`kill` du leader, compter les jobs enfilés pendant la fenêtre |
| Panne totale du central | jobs en file repris selon `missed_policy` ; jobs en cours terminés côté workers | `docker compose stop backend scheduler`, lancer un `demo.sleep` long, rallumer, vérifier résultat remonté |
| Perte du nœud Postgres | failover Patroni < 30 s (si 6.2 posé) | test Patroni hors repo |

Consigner les mesures réelles dans ce fichier après chaque exercice de chaos.
