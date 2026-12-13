from collections import Counter

from django.core.management.base import BaseCommand

from apps.integrations import saspay
from apps.subscriptions.online import SASPAY, active_provider, reconcile_saspay


class Command(BaseCommand):
    help = (
        "Relit chez SasPay chaque paiement d'abonnement en attente (DEC-133). À lancer "
        "périodiquement : aucun webhook SasPay n'est garanti d'arriver (avis perdu, session "
        "échouée sans redirection navigateur)."
    )

    def handle(self, *args, **options):
        if active_provider() != SASPAY:
            self.stdout.write("SasPay n'est pas le prestataire de paiement actif : rien à faire.")
            return
        if not saspay.is_configured():
            self.stdout.write("SasPay n'est pas configuré : rien à faire.")
            return
        outcomes = Counter(reconcile_saspay())
        if not outcomes:
            self.stdout.write("Aucun paiement SasPay en attente à relire.")
            return
        summary = ", ".join(f"{outcome} : {count}" for outcome, count in sorted(outcomes.items()))
        self.stdout.write(f"{sum(outcomes.values())} paiement(s) relu(s) chez SasPay — {summary}.")
