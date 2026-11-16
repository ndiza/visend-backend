# visend-backend

API REST de VISEND, construite avec Python 3.13, Django 5.2 LTS, Django REST Framework et PostgreSQL 18.

> **État :** modèle de données v1 (étape A1) et **catalogue vendeur filtré par niveau** (étape A2), **commandes vendeur** (étape A3) et **authentification** (inscription, code SMS, connexion, pièces justificatives). Voir la documentation centrale dans `../docs/`.

## Rôle du dépôt

Ce dépôt porte le modèle de données, les règles métier, l'API `/api/v1/`, le contrat OpenAPI (`openapi.yaml`), les intégrations avec les prestataires et les migrations. Les responsabilités détaillées sont dans `../docs/architecture/backend-architecture.md`.

## Prérequis

Docker et Docker Compose (v2). **Aucune installation Python locale n'est nécessaire** : tout tourne dans des conteneurs.

## Commandes

Toutes ces commandes ont été vérifiées le 16/11/2026.

| Commande | Effet |
|---|---|
| `make test` | Tests pytest sur un PostgreSQL réel (conteneur jetable) |
| `make coverage` | Tests + couverture, avec un seuil de 80 % |
| `make lint` / `make format` | ruff : lint et formatage |
| `make makemigrations` / `make check-migrations` | Génère les migrations, ou vérifie qu'aucune ne manque |
| `make check-deploy` | `manage.py check --deploy` sur les réglages de production |
| `make schema` | Régénère et valide `openapi.yaml` |
| `make verify` | lint + migrations + tests + check-deploy |
| `make build` | Image de production `visend-backend:local` |
| `make down` | Nettoie l'environnement de test |

Pour lancer toute la plateforme (proxy, frontend, base de données), utilisez `../visend-infrastructure`.

## Structure

```text
config/settings/   base · local · test · production
apps/core/         santé (/healthz), format d'erreur, identifiant de requête, pagination, logs JSON
apps/accounts/     utilisateur (rôle), profil vendeur et vérification
apps/subscriptions/ niveaux, abonnements, paiements
apps/catalog/      produits et médias
apps/inventory/    mouvements de stock
apps/logistics/    villes, livraisons, espèces, paiements mobiles
apps/orders/       commandes, lignes, historique des étapes
apps/commissions/  commissions et versements
apps/integrations/ webhooks des prestataires
apps/audit/        journal d'audit
tests/             tests transverses (sécurité des réglages)
```

## Variables d'environnement

Voir `.env.example`. Ce fichier ne contient que des valeurs fictives. **Ne jamais committer de `.env`.**

## Endpoints disponibles

| Endpoint | Description |
|---|---|
| `GET /healthz` | Santé du processus et de la base (200 ou 503) |
| `GET /api/schema/`, `GET /api/docs/` | Schéma OpenAPI et Swagger UI. **Uniquement** si `API_DOCS_ENABLED=true` (local et staging) |
| `/<DJANGO_ADMIN_URL>` | Admin Django, réservé aux superutilisateurs |
| `GET /api/v1/auth/csrf` | Pose le cookie CSRF (à appeler avant tout `POST`) |
| `POST /api/v1/auth/signup` | Inscription : crée toujours un **vendeur** (jamais un admin), connecte et envoie le code SMS |
| `POST /api/v1/auth/login` · `POST /api/v1/auth/logout` · `GET /api/v1/auth/me` | Session (identifiant = téléphone pour un vendeur). Message d'erreur neutre, tentatives limitées |
| `POST /api/v1/auth/phone/verify` · `POST /api/v1/auth/phone/resend` | Code SMS : 6 chiffres, validité, essais et renvoi limités |
| `PUT /api/v1/seller/profile/verification` | CNI (stockage privé, contenu vérifié) et compte Wave / Orange Money ; le compte attend la validation de l'admin |
| `GET /api/v1/seller/access` | Niveau visible, état de l'abonnement (actif, grâce, expiré), commande possible ou non et pourquoi (DEC-70, DEC-73, DEC-75) |
| `GET /api/v1/seller/products` | Catalogue filtré par niveau (DEC-21, DEC-23). Paramètres `search`, `available=true`, pagination |
| `GET /api/v1/seller/products/{id}` | Détail d'un produit visible ; 404 sinon |
| `GET /api/v1/seller/delivery-cities` | Grille des villes (Dakar gratuit, transport par ville) pour le formulaire de commande |
| `GET · POST /api/v1/seller/orders` | Mes commandes (filtre `status`) ; création avec contrôle du niveau, réservation du stock, en-tête `Idempotency-Key` |
| `GET /api/v1/seller/orders/{id}` | Détail : produits, client, totaux (à annoncer, commission attendue), libellé d'étape selon la zone, historique |
| `POST /api/v1/seller/orders/{id}/cancel` | Annulation tant que la commande est Nouvelle ou Confirmée (DEC-65) |
| `GET /api/v1/seller/products/{id}/media/{media_id}/download` | Téléchargement d'un média d'un produit visible (Nginx `X-Accel-Redirect` en production) |

## Contribuer

Suivez `../docs/operations/git-workflow.md` (branches, commits conventionnels) et `../docs/testing/quality-gates.md`. Lisez aussi le `CLAUDE.md` de ce dépôt.
