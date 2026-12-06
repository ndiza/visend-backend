"""Activation ou prolongation manuelle d'un abonnement par l'admin, en attendant Bictorys.

DEC-71 : renouvellement par paiement manuel. L'admin choisit le niveau, la durée, le moyen
de paiement, la référence et **la date de début** (aujourd'hui, ou à la suite de la période
en cours) : aucune règle de début n'est déduite à sa place. Montant = prix du niveau × mois.
DEC-130 : « upgrade » = montée de niveau en cours de période, tout de suite et jusqu'à la même
échéance, au prorata de la différence (même calcul que le paiement en ligne).
Tout est journalisé (DEC-97).
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.core.working_time import add_months
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.selectors import GRACE_PERIOD, last_paid_subscription, latest_paid_period

METHODS = ("wave", "orange_money", "cash")
MAX_MONTHS = 12


class SubscriptionError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def activate_subscription(
    seller: SellerProfile,
    *,
    admin,
    level: int,
    months: int,
    start: str,
    method: str,
    reference: str,
) -> Subscription:
    reference = (reference or "").strip()
    if method not in METHODS:
        raise SubscriptionError("invalid_method", "Moyen de paiement inconnu.")
    if not reference:
        raise SubscriptionError("reference_required", "Indiquez la référence du paiement.")
    if not 1 <= months <= MAX_MONTHS:
        raise SubscriptionError("invalid_months", f"Durée entre 1 et {MAX_MONTHS} mois.")
    plan = SubscriptionPlan.objects.filter(level=level, is_active=True).first()
    if plan is None:
        raise SubscriptionError("unknown_level", "Niveau inconnu.")

    now = timezone.now()
    with transaction.atomic():
        seller = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        current = last_paid_subscription(seller, now)
        if start == "now":
            starts_at = now
        elif start == "after_current":
            if current is None or current.ends_at + GRACE_PERIOD < now:
                raise SubscriptionError(
                    "no_current_period",
                    "Aucun abonnement en cours à prolonger : commencez aujourd'hui.",
                )
            # « À la suite » : exactement à la fin de la période précédente, même pendant
            # la grâce. Pour ne pas faire payer ces jours-là, l'admin choisit « aujourd'hui ».
            # B2/H5 : ancré sur la période payée la plus lointaine (pas sur « current », qui
            # peut être une période plus ancienne déjà dépassée par un paiement en avance).
            anchor = latest_paid_period(seller)
            starts_at = anchor.ends_at if anchor is not None else current.ends_at
        elif start == "upgrade":
            from apps.subscriptions.proration import upgrade_amount

            if current is None or current.ends_at <= now or current.plan_id >= level:
                raise SubscriptionError(
                    "no_upgrade",
                    "Pas de montée de niveau possible : il faut un abonnement en cours à un "
                    "niveau inférieur.",
                )
            starts_at = now
        else:
            raise SubscriptionError("invalid_start", "Début inconnu.")
        if start == "upgrade":
            ends_at = current.ends_at
            amount = upgrade_amount(plan.price_xof - current.plan.price_xof, now, ends_at)
            months = 0  # pas de mois entier : le reste de la période en cours
        else:
            ends_at = add_months(starts_at, months)
            amount = plan.price_xof * months

        # Un seul abonnement « actif » à la fois : l'ancien garde son historique de paiement.
        Subscription.objects.filter(seller=seller, status=Subscription.Status.ACTIVE).update(
            status=Subscription.Status.EXPIRED
        )
        subscription = Subscription.objects.create(
            seller=seller,
            plan=plan,
            price_xof=amount,
            starts_at=starts_at,
            ends_at=ends_at,
            status=Subscription.Status.ACTIVE,
        )
        try:
            with transaction.atomic():
                SubscriptionPayment.objects.create(
                    subscription=subscription,
                    provider=f"manual-{method}",
                    provider_reference=reference,
                    amount_xof=amount,
                    status=SubscriptionPayment.Status.SUCCEEDED,
                    paid_at=now,
                )
        except IntegrityError as exc:
            raise SubscriptionError(
                "duplicate_reference", "Ce paiement est déjà enregistré (même référence)."
            ) from exc
        record(
            admin,
            "subscription.activated",
            seller,
            before={"ends_at": current.ends_at.isoformat() if current else None},
            after={
                "level": level,
                "months": months,
                "starts_at": starts_at.isoformat(),
                "ends_at": ends_at.isoformat(),
                "amount_xof": amount,
                "provider": f"manual-{method}",
                "reference": reference,
            },
        )
        from apps.subscriptions.welcome import schedule_welcome_email

        schedule_welcome_email(subscription)  # DEC-157 : premier abonnement seulement
    return subscription
