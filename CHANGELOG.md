# Changelog — visend-backend

Format : [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/). Versionnement : SemVer.

## [Non publié]

### Ajouté

- Commissions : compte de destination et titulaire, gel (vendeur suspendu), détail par exemplaire gardé, `GET /seller/payouts`, filtre des versements, compteur `commissions_due`. Historique admin : « Étape : … ». 424 tests.
- Espace admin (DEC-95 à DEC-97) : journal complété (montant, référence, quantités) et lisible par commande et par vendeur ; devis de livraison `POST /admin/orders/{id}/delivery-quote` (mêmes calculs que la saisie) ; numéros de réception Wave / Orange Money réglables (`/admin/settings/receiving-accounts`) ; accueil admin `GET /admin/dashboard` (files de travail, espèces en retard après 24 h) ; recherche admin (commandes, vendeurs), filtre par livreur ; `next_steps` (étapes possibles calculées par le serveur) ; état des espèces et des paiements dans le détail admin. 418 tests.
- Commande `create_admin` (et `make create-admin NAME=…`) : administrateur VISEND au rôle « admin », mot de passe aléatoire affiché une seule fois. `createsuperuser` ne donnait pas ce rôle.
- Commandes vendeur : recherche `?search=` (nom ou bout de téléphone du client), libellé de chaque étape dans l'historique, commission de la commande et son échéance.

### Corrigé

- Totaux d'une commande après livraison : seuls les exemplaires gardés comptent (DEC-43, DEC-45) ; une commande partiellement livrée affichait le montant et la commission de la commande entière.

- `POST /seller/orders/quote` : récapitulatif avant validation (total à annoncer, transport, commission, ruptures), mêmes contrôles et mêmes montants que la création, sans rien créer ni réserver.
- Médias produit : `size_bytes` (taille affichée avant un téléchargement, vidéos jusqu'à 100 Mo).
- Catalogue vendeur trié dans l'ordre alphabétique français (collation ICU `fr-x-icu`).
- `GET /seller/orders/summary` : nombre de commandes du vendeur par étape (Accueil).
- `/seller/access` : `renewal_reminder` (rappel 3 jours avant l'échéance et le jour même, DEC-71) et `can_upgrade` (DEC-83).
- Inscription : `accept_terms` obligatoire (DEC-90), date d'acceptation dans `SellerProfile.terms_accepted_at` (migration `accounts.0006`).

### Modifié

- Livraison partielle (DEC-91) : les produits refusés ne reviennent plus en stock à la saisie de la livraison, mais quand l'admin confirme leur retour au dépôt (`POST /admin/orders/{id}/refused-return`, journalisé, une seule fois ; champ `Order.refused_returned_at`, migration `orders.0003` ; filtre admin `refused_return_pending`).
- Mot de passe : 8 caractères minimum au lieu de 10 ; les mots de passe courants restent refusés (DEC-88).

### Ajouté (étapes précédentes)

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
- Catalogue masqué aux vendeurs suspendus (DEC-80).
- **Commandes vendeur** (étape A3) :
  - `orders.services.create_order` : contrôle du droit de commander (abonnement, grâce, validation, suspension), produits visibles uniquement, une ligne par produit, prix et commission figés, ville de la grille (Dakar gratuit), **réservation du stock sous verrou** et refus global si le stock manque, historique, clé d'idempotence (une double soumission ne crée qu'une commande).
  - `transition` : enchaînements autorisés entre les 10 étapes (DEC-64) ; libération du stock à l'annulation et au retour au dépôt, jamais à l'échec (DEC-69).
  - Annulation : par le vendeur tant que la commande est Nouvelle ou Confirmée, par l'admin jusqu'avant l'expédition (DEC-65).
  - API : `/seller/orders` (liste, filtre, création, détail, annulation), `/seller/delivery-cities`. Libellé « Livrée » selon la zone (DEC-48). Format d'erreur standard avec détails.
  - Tests : création, totaux, figement des prix, stock, abus n° 2, comptes bloqués, idempotence, étapes, annulation, isolation entre vendeurs, **concurrence réelle sur la dernière unité**. 282 tests, couverture de 97 %.
- **Authentification et vérification des vendeurs** :
  - Inscription publique (toujours un vendeur, jamais un admin), téléphone normalisé comme identifiant, session Django, protection CSRF y compris pour les visiteurs (anti « login CSRF »), tentatives limitées (`auth` : 10/min).
  - Code SMS à 6 chiffres stocké en empreinte HMAC, validité de 10 min, 5 essais, renvoi après 60 s (valeurs PROPOSITION, PD-45).
  - Envoi des SMS derrière une interface : `console` (local, code dans les logs), `disabled` (production tant que PD-45 n'est pas tranchée ; `console` y est refusé au démarrage).
  - Dépôt de la CNI (JPG/PNG/WebP, 10 Mo, contenu réel vérifié) dans le stockage privé, et du compte Wave / Orange Money ; compte en attente de validation.
  - **Défaut trouvé et corrigé par les tests** : un essai de code raté était annulé avec la transaction, le nombre d'essais n'était donc pas limité.
  - Image Docker : dossier `/app/private_media` (droits 700).
  - 313 tests, couverture de 97 %. Parcours complet vérifié derrière Nginx.
- **Espace admin, partie A4a** :
  - Permission `IsAdminRole` ; un vendeur sur `/admin/*` reçoit 403 (suite « escalade de privilèges »).
  - Vendeurs : liste et détail (compte de versement, abonnement, taux de refus DEC-85), validation avec conditions (téléphone confirmé, pièces déposées), refus et suspension avec motif visible du vendeur, réactivation. CNI servie sans cache, consultation journalisée.
  - Commandes : file avec filtres, étapes confirmer / préparer / expédier (livreur ou transporteur obligatoire, DEC-52) / annuler, en une transaction avec journal d'audit.
  - Service `audit.record` ; champ `review_note` sur le profil vendeur.
  - 338 tests, couverture de 97 %.
- **Livraison, encaissement et commissions (étape A4b)** :
  - Saisie de la livraison : produits gardés ligne par ligne (refus partiel, produits refusés remis en stock), espèces contrôlées dans Dakar, refus total et absence.
  - Remise des espèces confirmée par l'admin (Dakar) et paiement mobile confirmé par l'admin (hors Dakar, transport dû en entier) : commande payée et commission créée par exemplaire gardé, due 24 h ouvrées après (lundi à vendredi).
  - Refus total hors de Dakar : somme due de 2 × le tarif de la ville après les 3 mois suivant l'inscription ; retenue sur les commissions suivantes, reste reporté et affiché au vendeur.
  - Versements validés par l'admin (un ou par lot), virement manuel, succès ou échec ; commissions gelées pour un vendeur suspendu ; « Commission versée » sur la commande.
  - 357 tests.
- Hachage des mots de passe en Argon2. Réglages de production durcis (vérifiés par `check --deploy`).
- Contrat OpenAPI vide `openapi.yaml`.
- Docker (cibles `dev` et `prod`), `compose.test.yml`, Makefile, ruff, pytest, coverage.
