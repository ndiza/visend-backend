"""Contrôles de mise en production des prestataires (`manage.py check --deploy`)."""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register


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


@register(Tags.security, deploy=True)
def moneyfusion_fee_rate_check(app_configs, **kwargs):
    """DEC-178 : un taux hors de 0..2000 points de base (0 à 20 %) est presque certainement
    une faute de réglage (ex. un pourcentage entré au lieu de points de base) ; jamais
    appliqué en silence (``apps.integrations.moneyfusion.total_with_fee_xof``), bloqué dès le
    démarrage à la place."""
    rate = settings.MONEYFUSION_FEE_BASIS_POINTS
    if 0 <= rate <= 2_000:
        return []
    return [
        Error(
            "MONEYFUSION_FEE_BASIS_POINTS doit être entre 0 et 2000 (0 à 20 %) ; valeur "
            f"actuelle : {rate}.",
            id="visend.E001",
        )
    ]
