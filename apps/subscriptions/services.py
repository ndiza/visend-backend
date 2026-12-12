"""Activation ou prolongation manuelle d'un abonnement par l'admin, en attendant Bictorys.

DEC-71 : renouvellement par paiement manuel. L'admin choisit le niveau, la durée, le moyen de
paiement et la référence. DEC-168 (reprend DEC-130 ; remplace DEC-161 et le point (1) de
DEC-165) : le même calcul de période et de prix que le paiement en ligne s'applique
(``apps.subscriptions.periods``), via trois intentions :

- ``now`` : démarre aujourd'hui, prix plein × mois. Sert à un premier abonnement, ou une
  reprise après coupure (ou pendant la grâce) — jamais à une montée, une descente, ni un
  renouvellement alors qu'une période est déjà en cours à ce niveau (l'admin doit choisir
  ``upgrade`` ou ``after_current``, selon le cas, pour ne perdre aucun jour).
- ``after_current`` : enchaîné à la fin de la période payée la plus lointaine, prix plein ×
  mois. Sert à un renouvellement au même niveau (y compris pendant la grâce), ou à une
  descente (DEC-168 : le niveau actuel est gardé jusque-là, rien n'est remplacé) — jamais à un
  changement de niveau pendant la grâce (échéance déjà passée : ça commence aujourd'hui).
- ``upgrade`` : montée immédiate jusqu'à la même échéance (avance comprise), au prorata de la
  différence de prix (``periods.upgrade_amount``) ; une ou plusieurs périodes déjà payées
  d'avance au même ancien niveau sont absorbées, jamais perdues.

Tout est journalisé (DEC-97).
"""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.core.working_time import add_months
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.periods import (
    NEW,
    UPGRADE,
    PeriodPlan,
    apply_period,
    current_for_planning,
    plan_period,
    quote,
)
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

    if start not in ("now", "after_current", "upgrade"):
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
        # DEC-168 : « en cours » pour décider si ce niveau est une montée ou une descente —
        # pas pendant la grâce (comme le devis et le paiement en ligne).
        live_current = current if current is not None and current.ends_at > now else None

        if start == "after_current":
            if current is None or current.ends_at + GRACE_PERIOD < now:
                raise SubscriptionError(
                    "no_current_period",
                    "Aucun abonnement en cours à prolonger : commencez aujourd'hui.",
                )
            if live_current is not None and live_current.plan_id < level:
                raise SubscriptionError(
                    "upgrade_starts_now",
                    "Une montée de niveau commence tout de suite : choisissez « Montée "
                    "immédiate ».",
                )
            # Relecture du 12/12 (bloquant 4) : pendant le délai de grâce, « à la suite »
            # ne vaut que pour un renouvellement au même niveau (I1, inchangé) — un
            # changement de niveau pendant la grâce s'ancrerait sur l'échéance déjà passée
            # (``latest_paid_period``) et casserait (``ends_at`` avant ``starts_at``). Un
            # changement de niveau pendant la grâce commence donc toujours aujourd'hui,
            # comme pour un vendeur déjà coupé.
            grace_current = current_for_planning(seller, now, grace_counts_as_current=True)
            if (
                live_current is None
                and grace_current is not None
                and grace_current.plan_id != level
            ):
                raise SubscriptionError(
                    "grace_level_change_starts_now",
                    "Pendant le délai de grâce, un changement de niveau commence "
                    "aujourd’hui : choisissez « Aujourd’hui ».",
                )
            period = plan_period(
                seller,
                plan,
                now,
                months=months,
                chain_same_level=True,
                # B1 (relecture 2/3) : la grâce ne compte comme période en cours que pour
                # « à la suite » (DEC-145) ; « aujourd'hui » garde le comportement d'origine.
                grace_counts_as_current=True,
            )
            amount = plan.price_xof * months
        elif start == "upgrade":
            if live_current is None or live_current.plan_id >= level:
                raise SubscriptionError(
                    "no_upgrade",
                    "Pas de montée de niveau possible : il faut un abonnement en cours à un "
                    "niveau inférieur.",
                )
            offer = quote(seller, plan, now)
            if offer.kind != UPGRADE:
                raise SubscriptionError(
                    "no_upgrade",
                    "Pas de montée de niveau possible : il faut un abonnement en cours à un "
                    "niveau inférieur.",
                )
            period = plan_period(seller, plan, now)
            amount = offer.amount_due_xof
            months = 0  # pas de mois entier : jusqu'à la même échéance (avance comprise)
        else:  # "now"
            if live_current is not None and live_current.plan_id < level:
                raise SubscriptionError(
                    "upgrade_starts_now",
                    "Une montée de niveau commence tout de suite : choisissez « Montée "
                    "immédiate ».",
                )
            if live_current is not None and live_current.plan_id > level:
                raise SubscriptionError(
                    "downgrade_starts_after_current",
                    "Une descente de niveau commence à la fin de la période déjà payée : "
                    "choisissez « à la suite ».",
                )
            # Relecture du 12/12 (bloquant 5) : un renouvellement au même niveau alors qu'une
            # période est déjà en cours doit s'enchaîner (« à la suite »), jamais repartir de
            # zéro aujourd'hui — sinon les jours restants de la période en cours sont perdus
            # (ou le vendeur paie deux fois la même période).
            if live_current is not None and live_current.plan_id == level:
                raise SubscriptionError(
                    "renewal_starts_after_current",
                    "Une période est déjà en cours à ce niveau : choisissez « à la suite » "
                    "pour ne pas perdre de jours.",
                )
            period = PeriodPlan(NEW, now, add_months(now, months), [])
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
