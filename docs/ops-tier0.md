# Ops — Tier 0 : jobs critiques avec secret scellé localement (chantier 6.4)

**Règle par défaut** : aucun secret de job n'est jamais persistant sur un
worker ; tout passe par la délivrance one-shot. **Exception courte et
explicite** : les jobs « Tier 0 » — ceux dont le coût de rater UNE occurrence
dépasse le coût d'une compromission locale — peuvent détenir LEUR secret
localement, **scellé**, avec un scope minimal (écrire sans lire).

## Critère d'admission (à documenter pour chaque job Tier 0)

> « Quel est le coût de rater UNE occurrence de ce job ? »

Exemples typiques : backup de nuit indispensable. Non-exemples : collecte de
métriques, rapports, nettoyages (rattrapables au prochain run).

## Mécanisme : systemd-credentials + TPM2

```bash
# Sur le worker, sceller le secret dans le TPM2 ( jamais en clair sur disque ) :
sudo systemd-creds encrypt --name=backup-enc --with-key=tpm2 \
    /etc/infra/backup.secret /etc/infra/backup.secret.cred
# Le .cred est chiffré TPM2 ; lisible uniquement par cette machine.
```

Le job Tier 0 est alors exécuté par un **timer systemd** local (pas par le
central) avec :

```ini
[Service]
LoadCredentialEncrypted=backup:/etc/infra/backup.secret.cred
# le secret n'est déchiffré qu'en mémoire, exposé via $CREDENTIALS_DIRECTORY
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
```

- **Scope minimal** : la credential est passée en variable d'environnement du
  process, jamais en argument (`ps`), jamais dans un fichier persistant.
- **Liste administrée explicitement** : chaque job Tier 0 est déclaré dans ce
  fichier (nom, machine, justification, date de revue) — tout le reste n'est
  PAS Tier 0.

## Revue

Revoir la liste Tier 0 à chaque trimestre : un job qui n'a pas eu besoin de
son secret local depuis 2 cycles doit repasser par la délivrance one-shot du
central.

| Job | Machine | Justification | Revue |
|---|---|---|---|
| _(aucun pour l'instant)_ | | | |
