"""E-mails de rappel d'échéance (DEC-145, DEC-149).

En plus de la bannière dans l'application, le vendeur reçoit un e-mail 5 jours avant
l'échéance et le jour même. La commande `send_renewal_reminders` est lancée chaque jour ;
la relancer ne renvoie jamais un e-mail déjà parti (une ligne par vendeur, échéance et sorte).
"""

from datetime import datetime

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.integrations.email import send_action_email
from apps.subscriptions.models import RenewalReminderEmail
from apps.subscriptions.selectors import catalog_access_for, renewal_reminder

_SUBJECTS = {
    "soon": "Votre abonnement Access Digital Groupe arrive à échéance",
    "today": "Votre abonnement Access Digital Groupe arrive à échéance aujourd'hui",
}


def _intro(kind: str, due: str) -> str:
    if kind == "today":
        return (
            f"Votre abonnement arrive à échéance aujourd'hui ({due}). Renouvelez-le pour "
            "continuer à vendre. Sans paiement, votre accès sera coupé 5 jours après l'échéance."
        )
    return (
        f"Votre abonnement arrive à échéance le {due}. Renouvelez-le pour continuer à vendre "
        "sans interruption."
    )


def send_renewal_reminders(now: datetime | None = None) -> int:
    """Envoie les rappels du jour. Renvoie le nombre d'e-mails envoyés."""
    now = now or timezone.now()
    sent_count = 0
    sellers = (
        SellerProfile.objects.select_related("user")
        .filter(subscriptions__ends_at__gte=now)
        .exclude(user__email="")
        .distinct()
    )
    for seller in sellers:
        access = catalog_access_for(seller, now)
        # I1/B2 : `renewal_reminder` filtre déjà le cas où une période payée commence à
        # cette échéance ou après (même règle que la bannière `SellerAccessView`).
        kind = renewal_reminder(seller, access, now)
        if kind is None or seller.status == SellerProfile.Status.SUSPENDED:
            continue
        due_date = timezone.localdate(access.ends_at)
        try:
            with transaction.atomic():
                log = RenewalReminderEmail.objects.create(
                    seller=seller, due_date=due_date, kind=kind
                )
        except IntegrityError:
            continue  # déjà traité pour cette échéance
        ok = send_action_email(
            to=seller.user.email,
            subject=_SUBJECTS[kind],
            greeting="Bonjour,",
            intro=_intro(kind, due_date.strftime("%d/%m/%Y")),
            action_label="Renouveler mon abonnement",
            link=f"{settings.FRONTEND_URL}/app/abonnement",
            outro="Si vous avez déjà renouvelé, ignorez ce message.",
        )
        if ok:
            log.sent = True
            log.save(update_fields=["sent", "updated_at"])
            sent_count += 1
        else:
            log.delete()  # échec : on retentera au prochain passage
    return sent_count
