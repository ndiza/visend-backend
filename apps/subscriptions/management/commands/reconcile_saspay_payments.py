from collections import Counter

from django.core.management.base import BaseCommand

from apps.integrations import moneyfusion, saspay
from apps.subscriptions.online import MONEYFUSION, SASPAY, reconcile_moneyfusion, reconcile_saspay

PROVIDERS = (
    (SASPAY, "SasPay", saspay.is_configured, reconcile_saspay),
    (MONEYFUSION, "MoneyFusion", moneyfusion.is_configured, reconcile_moneyfusion),
)


class Command(BaseCommand):
    help = (
        "Relit chez CHAQUE prestataire de paiement d'abonnement configuré (SasPay DEC-133, "
        "MoneyFusion DEC-169) ses paiements en attente, pas seulement le prestataire actif : "
        "un changement de PAYMENT_PROVIDER ne doit jamais laisser un paiement de l'ancien "
        "prestataire sans relecture (incident du 14/12/2026, DEC-166). À lancer "
        "périodiquement : aucun webhook n'est garanti d'arriver (avis perdu, session échouée "
        "sans redirection navigateur)."
    )

    def handle(self, *args, **options):
        configured = [
            (label, reconcile)
            for _, label, is_configured, reconcile in PROVIDERS
            if is_configured()
        ]
        if not configured:
            self.stdout.write(
                "SasPay n'est pas configuré et MoneyFusion n'est pas configuré : rien à faire."
            )
            return
        for label, reconcile in configured:
            outcomes = Counter(reconcile())
            if not outcomes:
                self.stdout.write(f"Aucun paiement {label} en attente à relire.")
                continue
            summary = ", ".join(
                f"{outcome} : {count}" for outcome, count in sorted(outcomes.items())
            )
            self.stdout.write(
                f"{sum(outcomes.values())} paiement(s) relu(s) chez {label} — {summary}."
            )
