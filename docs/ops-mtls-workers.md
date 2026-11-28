# Ops — mTLS central ↔ workers (chantier 6.3)

En scale-out multi-hôtes, le trafic backend ↔ worker ne doit pas transiter en
clair (les JWT et les réponses de délivrance de secrets y passent). Deux
options, par ordre de préférence :

## Option A — réseau overlay chiffré (Swarm/K8s)

```bash
docker network create -d overlay --opt encrypted --attachable infra_net
```

Toutes les stacks (central + workers) y sont attachées. Chiffrement IPsec
entre nœuds, aucun changement applicatif. Suffisant si tous les nœuds sont
administrés par le même exploitant.

## Option B — mTLS, un certificat client par worker

Idéal quand les workers vivent chez des tiers ou sur des hôtes moins sûrs.

1. **Émettre une CA interne** (une seule, gardée hors ligne) puis **un
   certificat client par worker**, CN = nom du worker (`workers.name`).
2. **Lier le fingerprint au JWT worker** : au login
   (`POST /auth/worker-login`), le backend compare le fingerprint du certificat
   présenté (header `X-Client-Cert-Fingerprint` posé par le proxy terminant le
   mTLS) à la colonne `workers.cert_fingerprint` ; mismatch → 403 + audit
   `worker_login_failed`. Le claim JWT reste le porteur de l'identité, le
   certificat ne fait que prouver la possession de la clé privée associée.
3. **Terminaison** : Traefik (ou nginx) en frontal du backend avec
   `tls.clientsCa` ; le header `X-Client-Cert-Fingerprint` (SHA-256 du DER) est
   forwardé au backend uniquement depuis le proxy (`TRUSTED_PROXIES`).
4. **Rotation** : réémettre le certificat, mettre à jour `cert_fingerprint`,
   révoquer l'ancien côté proxy (CRL/OCSP).

Le code backend lit le fingerprint via un header posé par le proxy de
confiance uniquement — un client qui forge le header directement est rejeté
car hors `TRUSTED_PROXIES`.
