"""Réglages des tests automatisés (PostgreSQL réel, jamais SQLite)."""

from .base import *  # noqa: F403

# Hachage rapide pour accélérer les tests uniquement.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
API_DOCS_ENABLED = True
REST_FRAMEWORK = {**REST_FRAMEWORK, "DEFAULT_THROTTLE_CLASSES": []}  # noqa: F405
