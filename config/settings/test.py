"""Réglages des tests automatisés (PostgreSQL réel, jamais SQLite)."""

from .base import *  # noqa: F403

# Hachage rapide pour accélérer les tests uniquement.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
API_DOCS_ENABLED = True
REST_FRAMEWORK = {  # noqa: F405
    **REST_FRAMEWORK,  # noqa: F405
    "DEFAULT_THROTTLE_CLASSES": [],
    "DEFAULT_THROTTLE_RATES": {"anon": None, "user": None, "auth": None},
}
SMS_BACKEND = "console"
