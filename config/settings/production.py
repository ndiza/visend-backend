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

# SMS (PD-45) : tant qu'aucun prestataire n'est branché, l'envoi est désactivé. Le mode
# « console » écrirait les codes dans les logs : il est interdit ici.
import os  # noqa: E402

from django.core.exceptions import ImproperlyConfigured  # noqa: E402

SMS_BACKEND = os.environ.get("SMS_BACKEND", "disabled")
if SMS_BACKEND == "console":
    raise ImproperlyConfigured("SMS_BACKEND=console est interdit en production.")

# E-mails (DEC-128) : le mode « console » écrirait les liens de connexion dans les journaux,
# il est interdit ici. Sans prestataire (EMAIL_HOST vide), rien n'est envoyé et
# `check --deploy` affiche l'avertissement visend.W001.
if EMAIL_BACKEND.endswith("console.EmailBackend"):  # noqa: F405
    if os.environ.get("EMAIL_BACKEND"):
        raise ImproperlyConfigured("EMAIL_BACKEND console est interdit en production.")
    EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
