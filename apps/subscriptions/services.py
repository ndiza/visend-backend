"""Activation ou prolongation manuelle d'un abonnement par l'admin, en attendant Bictorys.

DEC-71 : renouvellement par paiement manuel. L'admin choisit le niveau, la durée, le moyen
de paiement et la référence. DEC-161/DEC-165 (1) : la date de début n'est plus un choix libre
quand le niveau change — un changement de niveau commence toujours aujourd'hui, au prix plein
(``apps.subscriptions.periods``, remplace le prorata de DEC-130). Au même niveau, l'admin
choisit encore entre « aujourd'hui » et « à la suite de la période en cours ».
Tout est journalisé (DEC-97).
"""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.periods import apply_period, plan_period
from apps.subscriptions.selectors import GRACE_PERIOD, last_paid_subscription

METHODS = ("wave", "orange_money", "cash")
MAX_MONTHS = 12


class SubscriptionError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


# DEC-166 (PD-64, choix C) : fenêtre pendant laquelle un paiement en ligne en attente bloque
# tout nouveau paiement du même vendeur. Même durée que la relecture chez SasPay : au-delà,
# le paiement n'est plus relu et ne doit pas bloquer le vendeur indéfiniment.
PENDING_PAYMENT_WINDOW = timedelta(days=2)


def has_pending_payment(seller: SellerProfile, now) -> bool:
    """Vrai si le vendeur a un paiement d'abonnement en attente (récent)."""
    return SubscriptionPayment.objects.filter(
        subscription__seller=seller,
        status=SubscriptionPayment.Status.PENDING,
        created_at__gte=now - PENDING_PAYMENT_WINDOW,
    ).exists()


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

    if start not in ("now", "after_current"):
        raise SubscriptionError("invalid_start", "Début inconnu.")

    now = timezone.now()
    with transaction.atomic():
        seller = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        if has_pending_payment(seller, now):
            raise SubscriptionError(
                "payment_pending",
                "Ce vendeur a un paiement en ligne en attente. Attendez qu'il soit confirmé "
                "ou expiré avant d'activer un abonnement.",
            )
        current = last_paid_subscription(seller, now)
        if start == "after_current":
            if current is None or current.ends_at + GRACE_PERIOD < now:
                raise SubscriptionError(
                    "no_current_period",
                    "Aucun abonnement en cours à prolonger : commencez aujourd'hui.",
                )
            # DEC-161/DEC-165 (1) : un changement de niveau commence toujours aujourd'hui.
            if current.plan_id != level:
                raise SubscriptionError(
                    "level_change_starts_now", "Un changement de niveau commence aujourd'hui."
                )
        period = plan_period(
            seller,
            plan,
            now,
            months=months,
            chain_same_level=(start == "after_current"),
            # B1 (relecture 2/3) : la grâce ne compte comme période en cours que pour
            # « à la suite » (DEC-145) ; « aujourd'hui » garde le comportement d'origine.
            grace_counts_as_current=(start == "after_current"),
        )
        amount = plan.price_xof * months
        subscription = apply_period(seller, plan, period, price_xof=amount, now=now)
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
                "starts_at": period.starts_at.isoformat(),
                "ends_at": period.ends_at.isoformat(),
                "amount_xof": amount,
                "provider": f"manual-{method}",
                "reference": reference,
            },
        )
        from apps.subscriptions.welcome import schedule_welcome_email

        schedule_welcome_email(subscription)  # DEC-157 : premier abonnement seulement
    return subscription
