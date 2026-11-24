"""Contrôles de mise en production des prestataires (`manage.py check --deploy`)."""

from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def email_provider_check(app_configs, **kwargs):
    problems = []
    if not settings.EMAIL_HOST:
        problems.append(
            Warning(
                "Aucun prestataire d'e-mail : les liens de confirmation et de mot de passe "
                "oublié ne partent pas (renseigner EMAIL_HOST, EMAIL_HOST_USER, "
                "EMAIL_HOST_PASSWORD, DEFAULT_FROM_EMAIL).",
                id="visend.W001",
            )
        )
    if "localhost" in settings.FRONTEND_URL or "127.0.0.1" in settings.FRONTEND_URL:
        problems.append(
            Warning(
                "FRONTEND_URL pointe vers la machine locale : les liens des e-mails ne "
                "marcheront pas pour les vendeurs (mettre l'adresse publique du site).",
                id="visend.W002",
            )
        )
    return problems
