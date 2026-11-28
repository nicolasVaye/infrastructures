# Convention — scripts de job : jamais de credentials dans les logs (chantier 8.4)

Le flux des secrets est **à sens unique** : coffre → mémoire du worker →
cible. Les logs sont un flux de **retour** : tout ce qui y passe est scrubé
(substitution exacte de chaque valeur du scope → `[REDACTED:nom]`, puis
patterns génériques), mais le scrub est une ligne de défense, pas une raison
de relâcher la source.

## Règles pour les auteurs de scripts de job

1. **Ne jamais imprimer un secret** (mot de passe, token, clé privée), même en
   mode verbeux/debug. Le mode debug, quand il existe, exige l'élévation admin,
   est temporaire, audité, et scrubé comme le reste.
2. **Préférer les librairies qui masquent nativement** :
   - `requests` / `httpx` : passer les credentials en argument dédié, jamais
     dans l'URL (`https://user:pass@host` est loggé partout par défaut) ;
   - `psycopg` : mot de passe en paramètre de connexion, jamais dans la DSN
     logguée ;
   - ne pas `print()` des variables d'environnement contenant des secrets.
3. **Les URLs d'erreur ne doivent pas contenir de credentials** — attraper et
   reformuler (`except` → message sans l'URL complète si elle embarque
   `user:pass@`).
4. **Ne pas dumper la mémoire** (`repr` d'objets, `traceback` de variables
   locales verbeux, `locals()` imprimé) : une traceback peut contenir un
   secret. Laisser la traceback standard ; le scrub la nettoie côté worker.
5. **Lockfile obligatoire** (D9) : `requirements.txt` avec `name==version` sur
   chaque ligne, ou `uv.lock`. Le script ne doit **jamais** installer lui-même
   des dépendances (`pip install` exécute du code arbitraire).

## Détection

Chaque match du scrub génère un audit `log_redacted` (job + nom du secret
concerné, jamais la valeur), consultable côté admin : c'est le signal pour
aller corriger le script à la source.
