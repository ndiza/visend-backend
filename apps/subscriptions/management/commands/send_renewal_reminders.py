from django.core.management.base import BaseCommand

from apps.subscriptions.reminders import send_renewal_reminders


class Command(BaseCommand):
    help = "Envoie les rappels d'échéance du jour par e-mail (DEC-149). Chaque jour."

    def handle(self, *args, **options):
        count = send_renewal_reminders()
        self.stdout.write(f"{count} rappel(s) envoyé(s).")
