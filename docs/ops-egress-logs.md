# Ops — egress des workers et canaux de logs (chantiers 5.3 et 8.2)

## Filtrage egress (5.3)

Un worker compromis ne doit pouvoir joindre que :

1. l'API centrale (`BACKEND_URL`) ;
2. le(s) dépôt(s) git des sources de ses jobs ;
3. les cibles légitimes des jobs (paramétrées par type de job, ex. une API
   cible, une base de données).

Mise en œuvre : règles nftables/iptables sur l'hôte worker (ou `network_policy`
K8s), par exemple :

```nft
table inet worker_egress {
  chain output {
    type filter hook output priority 0; policy drop;
    oif "lo" accept
    # API centrale
    ip daddr <IP_CENTRAL> tcp dport 443 accept
    # dépôts git autorisés (résolvez et épinglez les IP, ou sortez en 443
    # vers les domaines git déclarés via une allowlist de noms)
    tcp dport { 22, 443 } accept   # git ssh/https — restreindre par domaine si possible
    # cibles légitimes des jobs : à lister explicitement par worker
    # ip daddr <IP_CIBLE> accept
    ct state established,related accept
  }
}
```

Règle d'or : **policy drop par défaut**, chaque destination ajoutée est une
décision explicite et documentée. Tester avec un job qui tente de joindre une
destination non listée → connexion refusée, job en erreur propre.

## Canaux de logs : AUCUN brut ne doit en sortir (8.2)

Le worker est le seul à voir le brut ; tout ce qui remonte est scrubé en bloc
avant persistance. Donc :

- **Ne PAS brancher** journald/syslog du host, `docker logs`, ELK/Loki/Sentry
  sur le flux brut du process worker tant que le nettoyage n'est pas garanti
  en amont.
- **Conteneur worker** : le `worker/Dockerfile` démarre le process en
  utilisateur non-root dédié ; en compose/stack, désactivez le driver de logs
  ou n'y envoyez que le flux déjà nettoyé :

```yaml
  local-worker:
    logging:
      driver: "none"        # ou json-file avec rotation — JAMAIS de brut externe
```

- Le worker lui-même loggue uniquement des événements structuraux (login OK,
  job claim, erreur scrubée) — jamais de valeur de secret, jamais de sortie de
  script non scrubée.

## Convention scripts de job (8.4)

**Un script de job ne loggue JAMAIS de credentials.** Voir
`docs/job-script-conventions.md`.
