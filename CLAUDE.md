# CLAUDE.md — visend-backend

Ce fichier complète le `CLAUDE.md` racine de l'espace de travail, qu'il faut lire en premier. On n'y trouve que les règles propres au backend.

## Commandes

Tout passe par `make`, et tout s'exécute dans Docker : `make test`, `make lint`, `make check-migrations`, `make check-deploy`, `make schema`, `make verify`. Lancez `make verify` avant de déclarer une tâche terminée.

## Architecture (docs/architecture/backend-architecture.md)

- Couches : `models.py` (données et contraintes), `selectors.py` (**toutes** les lectures qui portent une règle), `services.py` (**toutes** les écritures métier, transactionnelles), `api/` (serializers, vues, permissions, sans logique métier), `apps/integrations/` (prestataires).
- **Visibilité par niveau (DEC-21, DEC-23) :** toute lecture vendeur du catalogue et toute création de commande passent par `catalog.selectors.visible_products_for(seller)`. N'interrogez jamais `Product.objects` directement depuis une vue vendeur.
- **Isolation entre vendeurs :** le vendeur vient de `request.user`, jamais des données de la requête. Un objet hors périmètre renvoie 404.
- **Montants :** entiers en XOF, champs suffixés `_xof` (ADR-0005). Jamais de `float`.
- **Argent :** idempotence obligatoire, journal d'audit, aucune règle tirée de `pending-decisions.md`.

## Tests

- Pytest sur **PostgreSQL** (`compose.test.yml`), jamais SQLite.
- Chaque règle `BR-*` implémentée a un test qui cite son identifiant.
- Les suites obligatoires sont listées dans `docs/testing/testing-strategy.md §4`.

## Migrations

Générez-les avec `make makemigrations`, relisez-les et committez-les. Pas de modification destructive dans la même version que le code qui cesse d'utiliser la colonne.

## Contrat d'API

Après toute modification d'endpoint, lancez `make schema` et committez `openapi.yaml` (ADR-0011).
