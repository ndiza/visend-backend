from collections import Counter

from django.core.management.base import BaseCommand

from apps.integrations import moneyfusion, saspay
from apps.subscriptions.online import (
    MONEYFUSION,
    SASPAY,
    active_provider,
    reconcile_moneyfusion,
    reconcile_saspay,
)


class Command(BaseCommand):
    help = (
        "Relit chez le prestataire de paiement actif (SasPay DEC-133, ou MoneyFusion DEC-169) "
        "chaque paiement d'abonnement en attente. À lancer périodiquement : aucun webhook "
        "n'est garanti d'arriver (avis perdu, session échouée sans redirection navigateur)."
    )

    def handle(self, *args, **options):
        provider = active_provider()
        if provider == MONEYFUSION:
            label, is_configured, reconcile = (
                "MoneyFusion",
                moneyfusion.is_configured,
                reconcile_moneyfusion,
            )
        elif provider == SASPAY:
            label, is_configured, reconcile = "SasPay", saspay.is_configured, reconcile_saspay
        else:
            self.stdout.write(
                "Ni SasPay ni MoneyFusion n'est le prestataire de paiement actif : rien à faire."
            )
            return
        if not is_configured():
            self.stdout.write(f"{label} n'est pas configuré : rien à faire.")
            return
        outcomes = Counter(reconcile())
        if not outcomes:
            self.stdout.write(f"Aucun paiement {label} en attente à relire.")
            return
        summary = ", ".join(f"{outcome} : {count}" for outcome, count in sorted(outcomes.items()))
        self.stdout.write(f"{sum(outcomes.values())} paiement(s) relu(s) chez {label} — {summary}.")
