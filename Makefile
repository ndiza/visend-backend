# Commandes du backend. Tout s'exécute dans Docker : aucune installation Python locale requise.
COMPOSE := docker compose -f compose.test.yml
export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

.DEFAULT_GOAL := help
.PHONY: help build test coverage lint format makemigrations check-migrations check-deploy schema verify down

help: ## Liste les commandes
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

build: ## Construit l'image de production
	docker build --target prod -t visend-backend:local .

test: ## Lance les tests (PostgreSQL réel)
	$(COMPOSE) run --rm tests pytest

coverage: ## Tests + rapport de couverture (seuil 80 %)
	$(COMPOSE) run --rm tests sh -c "coverage run -m pytest && coverage report --fail-under=80"

lint: ## Lint et vérification du formatage (ruff)
	$(COMPOSE) run --rm --no-deps tests sh -c "ruff check . && ruff format --check ."

format: ## Formate le code (ruff)
	$(COMPOSE) run --rm --no-deps tests ruff format .

makemigrations: ## Génère les migrations
	$(COMPOSE) run --rm tests python manage.py makemigrations

check-migrations: ## Échoue si une migration manque
	$(COMPOSE) run --rm tests python manage.py makemigrations --check --dry-run

check-deploy: ## Contrôles de sécurité Django des réglages de production
	# B9 : EMAIL_HOST/FRONTEND_URL sont des valeurs factices locales (domaine .example,
	# réservé à la documentation par la RFC 2606 : jamais un vrai domaine), seulement pour
	# que cette commande ressemble à un environnement de production configuré (sinon
	# visend.W001/W002 s'affichent, mais pas pour une vraie faute de l'environnement réel :
	# voir apps/integrations/tests/test_deploy_check_no_warnings.py).
	$(COMPOSE) run --rm \
		-e DJANGO_SETTINGS_MODULE=config.settings.production \
		-e DJANGO_ALLOWED_HOSTS=visend.example \
		-e DJANGO_SECRET_KEY=$$(head -c 48 /dev/urandom | base64 | tr -d '/+=\n') \
		-e EMAIL_HOST=smtp-relay.brevo.com \
		-e FRONTEND_URL=https://accessdigitalgroupe.example \
		tests python manage.py check --deploy --fail-level WARNING

schema: ## Régénère et valide openapi.yaml (contrat d'API, ADR-0011)
	$(COMPOSE) run --rm tests python manage.py spectacular --file openapi.yaml --validate

verify: lint check-migrations test check-deploy ## Toutes les barrières qualité locales

down: ## Arrête et nettoie l'environnement de test
	$(COMPOSE) down -v --remove-orphans
