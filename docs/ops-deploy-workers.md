# Ops — installer et déployer un worker (D10)

Le worker est un **point d'entrée installable du monorepo** : le package
`worker/` n'a comme dépendance que `shared` (+ httpx + pyjwt) — **aucun driver
Postgres, aucun accès base** (D5). Il s'installe sur n'importe quel serveur Linux
et ne parle qu'à l'API centrale.

## Installation (par serveur)

```bash
# 1. Copier le package worker/ + shared/ sur le serveur (ou cloner le monorepo)
# 2. Environnement Python
cd worker
uv sync --extra dev        # ou: python -m venv .venv && .venv/bin/pip install -e ../shared httpx pyjwt

# 3. Créer le worker côté central (UNE fois, par admin) :
#    - page admin "Workers" → "Créer un worker" → nom + allowlist CIDR
#      (ex. 203.0.113.7/32) → la clé API s'affiche UNE SEULE fois
#    - ou via l'API : POST /workers (admin + 2FA) → réponse contient api_key
#    - ou au boot du central : SEED_WORKER_NAME + SEED_WORKER_API_KEY dans .env

# 4. Configurer le worker (env du process / systemd)
export BACKEND_URL=https://central.example.com
export WORKER_NAME=vm-backup-01
export WORKER_API_KEY=<clé affichée une seule fois>
# optionnels :
# export WORKER_POLL_INTERVAL=1     # s, boucle de claim au repos
# export WORKER_BATCH_SIZE=5        # jobs réclamés par claim
# export WORKER_WORKDIR=/var/tmp/infra-worker   # répertoire de travail éphémère

# 5. Lancer
uv run python -m app.worker
# ou en service systemd (voir plus bas)
```

## Image Docker

`worker/Dockerfile` : image dédiée, utilisateur **non-root** (`worker`), git +
ssh préinstallés (fetch des sources), aucun credential en ARG/ENV. Le driver de
logs du conteneur doit être désactivé ou ne recevoir que le flux nettoyé —
voir `docs/ops-egress-logs.md`.

```bash
docker build -f worker/Dockerfile -t infra-worker:TAG .
docker run -d --name infra-worker \
  -e BACKEND_URL=https://central.example.com \
  -e WORKER_NAME=vm-backup-01 \
  -e WORKER_API_KEY=... \
  --log-driver none \
  --network <overlay chiffré ou mTLS> \
  infra-worker:TAG
```

Dans Swarm, la stack `docker-stack.yaml` déploie `infra-worker` en service
répliqué (scale horizontal libre).

## Service systemd (hôte nu)

```ini
[Unit]
Description=infra execution worker
After=network-online.target

[Service]
Type=simple
User=worker
WorkingDirectory=/opt/infra/worker
EnvironmentFile=/etc/infra/worker.env   # BACKEND_URL, WORKER_NAME, WORKER_API_KEY (chmod 600, root:worker)
ExecStart=/opt/infra/worker/.venv/bin/python -m app.worker
Restart=always
RestartSec=5
# confinement : pas de nouveau privilège, capacités minimales
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/tmp/infra-worker

[Install]
WantedBy=multi-user.target
```

## Déploiement en flotte (Ansible, etc.) — HORS périmètre de ce repo

La mécanique de déploiement sur les serveurs distants (Ansible, cloud-init…)
appartient à l'exploitant. Ce repo livre **l'artefact installable** (package
`worker/`, `worker/Dockerfile`, cette doc). Un playbook type : copier le
package, écrire `/etc/infra/worker.env` (vault Ansible) avec la clé émise par
l'admin, activer le service systemd, ouvrir l'egress selon
`docs/ops-egress-logs.md`.

## Vérification

- Page admin **Workers** : le worker apparaît « en ligne » (< 5 min après le
  premier heartbeat), « déconnecté » au-delà.
- Soumettre un `demo.sleep` → il passe `running` chez ce worker puis
  `succeeded` ; le log scrubé est consultable (admin + 2FA).
- Retirer le worker de l'allowlist CIDR (ou révoquer sa clé, page Workers →
  « Révoquer ») → login refusé (audit `worker_login_failed`), tokens de ses jobs
  en cours révoqués (ils échouent côté central).
