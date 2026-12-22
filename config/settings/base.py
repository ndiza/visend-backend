"""Réglages communs à tous les environnements.

Les valeurs propres à un environnement viennent des variables d'environnement
(voir .env.example). Aucun secret ne doit être écrit ici.
"""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise ImproperlyConfigured(f"Variable d'environnement manquante : {name}")
    return value


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "drf_spectacular",
    "apps.core",
    "apps.accounts",
    "apps.audit",
    "apps.subscriptions",
    "apps.catalog",
    "apps.inventory",
    "apps.logistics",
    "apps.orders",
    "apps.commissions",
    "apps.integrations",
    "apps.messaging",
]

MIDDLEWARE = [
    "apps.core.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {"default": dj_database_url.parse(env("DATABASE_URL"), conn_max_age=60)}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Modèle utilisateur personnalisé, avec un rôle (vendeur par défaut, admin attribué à la main).
AUTH_USER_MODEL = "accounts.User"

# Hachage Argon2 en priorité (docs/security/security-architecture.md §2).
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},  # DEC-88 ; mots de passe courants refusés ci-dessous
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fr"
TIME_ZONE = "UTC"  # Stockage en UTC ; affichage Africa/Dakar côté frontend (UTC+0).
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", str(BASE_DIR / "media")))
# Pièces d'identité des vendeurs (DEC-75) : hors de MEDIA_ROOT, jamais servies par Nginx.
PRIVATE_MEDIA_ROOT = Path(env("DJANGO_PRIVATE_MEDIA_ROOT", str(BASE_DIR / "private_media")))

# Session par cookie, même origine (ADR-0006).
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = False  # Le frontend lit le jeton CSRF pour l'envoyer en en-tête.

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.StandardPagination",
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    # « auth » : inscription, connexion, code SMS (protection contre la force brute).
    "DEFAULT_THROTTLE_RATES": {"anon": "60/min", "user": "600/min", "auth": "10/min"},
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Access Digital Groupe API",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # Noms explicites des énumérations « status » pour un contrat d'API lisible (ADR-0011).
    "ENUM_NAME_OVERRIDES": {
        "SellerStatusEnum": "apps.accounts.models.SellerProfile.Status",
        "OrderStatusEnum": "apps.orders.models.Order.Status",
        "MediaKindEnum": "apps.catalog.models.ProductMedia.Kind",
        "StockMovementKindEnum": [("entry", "Entrée en stock"), ("correction", "Correction")],
        # B9 : "trial" ajouté (oublié jusque là), sinon ce nom ne correspond à aucun des
        # champs "subscription_state"/"state" réels (5 valeurs), qui se retrouvaient alors
        # nommés automatiquement "StateEnum" au lieu de ce nom explicite.
        "SubscriptionStateEnum": [
            ("none", "none"),
            ("trial", "trial"),
            ("active", "active"),
            ("grace", "grace"),
            ("expired", "expired"),
        ],
        "PayoutWalletEnum": "apps.accounts.models.SellerProfile.PayoutWallet",
        "DisputeReasonEnum": "apps.orders.models.Dispute.Reason",
        "DisputeStatusEnum": "apps.orders.models.Dispute.Status",
    },
}

# Documentation interactive de l'API : activée uniquement en local et en staging.
API_DOCS_ENABLED = os.environ.get("API_DOCS_ENABLED", "false").lower() == "true"
# Envoi des SMS (DEC-75, prestataire à choisir : PD-45). « console » écrit le code dans les logs :
# réservé au développement local et aux tests. « disabled » refuse tout envoi.
SMS_BACKEND = os.environ.get("SMS_BACKEND", "console")

# DEC-124 : paiement en ligne des abonnements par Bictorys. Sans clé, le paiement en ligne est
# désactivé et l'interface propose WhatsApp. Bac à sable par défaut ; production :
# BICTORYS_BASE_URL=https://api.bictorys.com avec les clés de production.
BICTORYS_API_KEY = os.environ.get("BICTORYS_API_KEY", "")
BICTORYS_WEBHOOK_SECRET = os.environ.get("BICTORYS_WEBHOOK_SECRET", "")
BICTORYS_BASE_URL = os.environ.get("BICTORYS_BASE_URL", "https://api.test.bictorys.com")

# DEC-133/DEC-169 : prestataire de paiement actif (« bictorys », « saspay » ou « moneyfusion »).
# SasPay : bac à sable par défaut ; production : SASPAY_BASE_URL=https://api.saspay.me avec une
# clé sk_live_. SasPay et Bictorys restent branchés en réserve, inactifs, après DEC-169.
PAYMENT_PROVIDER = os.environ.get("PAYMENT_PROVIDER", "bictorys")
SASPAY_API_KEY = os.environ.get("SASPAY_API_KEY", "")
SASPAY_WEBHOOK_SECRET = os.environ.get("SASPAY_WEBHOOK_SECRET", "")
SASPAY_BASE_URL = os.environ.get("SASPAY_BASE_URL", "https://sandbox-api.saspay.me")

# DEC-169 : MoneyFusion. Pas de clé séparée : l'adresse d'API ci-dessous est propre au compte
# marchand et sert à la fois d'identifiant et de secret (jamais journalisée). Le fondateur la
# copie lui-même dans le .env du serveur (PD-66) ; vide par défaut (paiement en ligne désactivé).
MONEYFUSION_API_URL = os.environ.get("MONEYFUSION_API_URL", "")

# DEC-178 : frais MoneyFusion ajoutés au moment du paiement (le réglage dans le compte
# MoneyFusion seul n'a pas suffi : Access Digital Groupe n'a reçu que 9 603 F sur 9 900 F le
# 14/12/2026). Points de base (1/100 de %), un entier — jamais de flottant — réglable sans
# changer le code. 300 = 3 %, observé avec Wave le 14/12/2026. Doit rester entre 0 et 2000
# (0 à 20 %) : hors plage, `manage.py check --deploy` échoue (visend.E001, voir
# apps/integrations/checks.py) plutôt que d'appliquer silencieusement un mauvais taux.
MONEYFUSION_FEE_BASIS_POINTS = int(os.environ.get("MONEYFUSION_FEE_BASIS_POINTS", "300"))

# DEC-116 : e-mails (confirmation d'adresse, mot de passe oublié). DEC-128 : prestataire branché
# par SMTP standard (Brevo recommandé, tout prestataire SMTP convient). Sans EMAIL_HOST, les
# e-mails s'affichent dans les journaux du serveur (développement uniquement).
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "true").lower() == "true"
EMAIL_TIMEOUT = 10  # secondes : un prestataire lent ne bloque pas l'inscription
EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND") or (
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend"
)
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL", "Access Digital Groupe <no-reply@accessdigitalgroupe.com>"
)
# Adresse du site, pour les liens envoyés par e-mail.
FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://localhost:5173").rstrip("/")
# Code SMS : PROPOSITION — NON VALIDÉE (valeurs à confirmer avec le prestataire, PD-45).
PHONE_CODE_TTL_SECONDS = 10 * 60
PHONE_CODE_MAX_ATTEMPTS = 5
PHONE_CODE_RESEND_SECONDS = 60
# DEC-175 : délai minimal entre deux renvois de l'e-mail de confirmation (compté en base).
EMAIL_CONFIRMATION_RESEND_SECONDS = int(os.environ.get("EMAIL_CONFIRMATION_RESEND_SECONDS", 60))
# Code de changement de compte de versement (DEC-158) : valeurs confirmées par DEC-167.
PAYOUT_CODE_TTL_SECONDS = int(os.environ.get("PAYOUT_CODE_TTL_SECONDS", 15 * 60))
PAYOUT_CODE_MAX_ATTEMPTS = int(os.environ.get("PAYOUT_CODE_MAX_ATTEMPTS", 5))
PAYOUT_CODE_RESEND_SECONDS = int(os.environ.get("PAYOUT_CODE_RESEND_SECONDS", 60))
# Plafonds de protection du changement de compte de versement (relecture, devsecops) :
# Confirmés par DEC-167. Comptés en base (journal d'audit), jamais en cache.
PAYOUT_CHANGE_MAX_CODES_PER_DAY = int(os.environ.get("PAYOUT_CHANGE_MAX_CODES_PER_DAY", 3))
PAYOUT_CHANGE_MAX_FAILURES_PER_DAY = int(os.environ.get("PAYOUT_CHANGE_MAX_FAILURES_PER_DAY", 10))
PAYOUT_PASSWORD_MAX_FAILURES = int(os.environ.get("PAYOUT_PASSWORD_MAX_FAILURES", 5))
PAYOUT_PASSWORD_LOCKOUT_SECONDS = int(os.environ.get("PAYOUT_PASSWORD_LOCKOUT_SECONDS", 3600))
# Lien WhatsApp de l'e-mail d'alerte « compte de versement modifié ».
SUPPORT_WHATSAPP_NUMBER = os.environ.get("SUPPORT_WHATSAPP_NUMBER", "")
# Limites de fichiers de la messagerie (DEC-162) : valeurs confirmées par DEC-170, protection
# du disque (modèle Amazon / WhatsApp), pas une règle métier. Un changement demande un
# redémarrage, pas un redéploiement.
MESSAGE_MAX_FILES_PER_MESSAGE = int(os.environ.get("MESSAGE_MAX_FILES_PER_MESSAGE", 5))
MESSAGE_MAX_FILES_PER_DAY = int(os.environ.get("MESSAGE_MAX_FILES_PER_DAY", 30))
MESSAGE_MAX_BYTES_PER_DAY = int(os.environ.get("MESSAGE_MAX_BYTES_PER_DAY", 150 * 1024 * 1024))
# URL de l'admin Django (réservée aux superutilisateurs, voir backend-architecture §10).
DJANGO_ADMIN_URL = env("DJANGO_ADMIN_URL", "django-admin/")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "apps.core.logging.JsonFormatter"}},
    "handlers": {"stdout": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["stdout"], "level": env("LOG_LEVEL", "INFO")},
}
