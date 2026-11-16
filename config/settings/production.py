"""Réglages de staging et de production.

Vérification : `python manage.py check --deploy --settings=config.settings.production`.
"""

from .base import *  # noqa: F403

DEBUG = False

# TLS terminé par Nginx, qui transmet X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]  # Sonde interne en HTTP sur le réseau Docker.
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
# Le préchargement HSTS engage durablement le domaine : décision à prendre avant la production
# (docs/security/security-checklist.md). L'avertissement W021 est donc volontairement masqué.
SECURE_HSTS_PRELOAD = False
SILENCED_SYSTEM_CHECKS = ["security.W021"]
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
X_FRAME_OPTIONS = "DENY"
