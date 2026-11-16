# Changelog — visend-backend

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/). Versionnement : SemVer.

## [Non publié]

### Ajouté

- Socle Django 5.2 LTS + DRF : réglages par environnement, `/healthz`, format d'erreur JSON unique, en-tête `X-Request-ID`, pagination standard, logs JSON.
- Modèle utilisateur personnalisé `accounts.User` et sa migration initiale.
- **Modèle de données v1** (étape A1), à partir des décisions DEC-01 à DEC-76 :
  - `accounts` : rôle (vendeur par défaut, admin attribué à la main), identifiant public, `SellerProfile` (particulier ou entreprise, téléphone unique, CNI en stockage privé, compte de versement, statut de validation par l'admin).
  - `subscriptions` : 4 niveaux créés par migration (9 900 à 24 900 XOF), abonnements (un seul actif), paiements.
  - `catalog` : produits (montants positifs, identifiant public), médias (MP4 ≤ 100 Mo, JPG/PNG/WebP ≤ 10 Mo).
  - `inventory` : mouvements de stock en ajout seul (réservation, libération, retour).
  - `logistics` : grille des villes (Dakar gratuit), tentatives de livraison, remise des espèces, paiement mobile hors de Dakar.
  - `orders` : commandes (10 étapes, client final, frais figés), lignes (quantité gardée, commission par exemplaire), historique des étapes.
  - `commissions` : commissions (validation par l'admin obligatoire) et versements (clé d'idempotence, par lot).
  - `integrations` : webhooks idempotents. `audit` : journal d'audit en ajout seul.
- Stockage privé `PrivateMediaStorage` pour les pièces d'identité, sans URL publique (réglage `DJANGO_PRIVATE_MEDIA_ROOT`).
- 79 tests (contraintes en base, journaux en ajout seul, stockage privé), couverture de 97 %.
- **Catalogue vendeur et visibilité par niveau** (étape A2) :
  - `subscriptions.selectors.catalog_access_for` : niveau visible = dernier niveau payé, 3 jours de grâce, commande bloquée après la grâce ou tant que le compte n'est pas validé (DEC-21, DEC-70, DEC-73, DEC-75).
  - `catalog.selectors.visible_products_for` : point de passage unique de la visibilité (DEC-23).
  - API : `GET /api/v1/seller/access`, `/seller/products` (liste, recherche, filtre de disponibilité), `/seller/products/{id}`, téléchargement des médias via `X-Accel-Redirect`.
  - Permission `IsSeller` : les admins et les visiteurs n'accèdent pas aux routes vendeur.
  - Identifiant public des médias (migration en trois temps).
  - Suite obligatoire « visibilité par niveau » : table de vérité (8 commissions × 4 niveaux) × liste, détail, recherche, médias ; scénarios d'abus 1, 3, 4 et 5 ; test d'architecture. 237 tests, couverture de 98 %.
  - `openapi.yaml` régénéré.
- Hachage des mots de passe en Argon2. Réglages de production durcis (vérifiés par `check --deploy`).
- Contrat OpenAPI vide `openapi.yaml`.
- Docker (cibles `dev` et `prod`), `compose.test.yml`, Makefile, ruff, pytest, coverage.
