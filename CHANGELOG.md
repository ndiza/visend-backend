# Changelog — visend-backend

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/). Versionnement : SemVer.

## [Non publié]

### Ajouté

- Socle Django 5.2 LTS + DRF : réglages par environnement, `/healthz`, format d'erreur JSON unique, en-tête `X-Request-ID`, pagination standard, logs JSON.
- Modèle utilisateur personnalisé `accounts.User` (sans champ métier) et sa migration initiale.
- Hachage des mots de passe en Argon2. Réglages de production durcis (vérifiés par `check --deploy`).
- Contrat OpenAPI vide `openapi.yaml`.
- Docker (cibles `dev` et `prod`), `compose.test.yml`, Makefile, ruff, pytest, coverage.
