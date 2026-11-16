"""Vérifie que les réglages de production restent sûrs (docs/security/security-checklist.md)."""

import importlib

import pytest


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setenv("DJANGO_SECRET_KEY", "valeur-de-test-uniquement-" + "x" * 40)
    monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", "visend.example")
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@localhost:5432/db")
    import config.settings.production as module

    return importlib.reload(module)


def test_debug_is_disabled(production):
    assert production.DEBUG is False


def test_cookies_are_secure_and_httponly(production):
    assert production.SESSION_COOKIE_SECURE is True
    assert production.SESSION_COOKIE_HTTPONLY is True
    assert production.CSRF_COOKIE_SECURE is True


def test_https_and_hsts_are_enforced(production):
    assert production.SECURE_SSL_REDIRECT is True
    assert production.SECURE_HSTS_SECONDS >= 31536000


def test_api_docs_are_disabled_by_default(production):
    assert production.API_DOCS_ENABLED is False


def test_argon2_is_the_default_password_hasher(production):
    assert production.PASSWORD_HASHERS[0].endswith("Argon2PasswordHasher")


def test_missing_secret_key_fails_loudly(monkeypatch):
    from django.core.exceptions import ImproperlyConfigured

    import config.settings.base as base

    monkeypatch.delenv("DJANGO_SECRET_KEY", raising=False)
    with pytest.raises(ImproperlyConfigured):
        importlib.reload(base)
    monkeypatch.setenv("DJANGO_SECRET_KEY", "restauration-apres-test")
    importlib.reload(base)
