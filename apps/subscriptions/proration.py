"""Changement de niveau en cours de période, comme les autres SaaS (DEC-130).

- Pas d'abonnement en cours (aucun, essai, coupé) : un mois au prix plein, dès maintenant.
- Même niveau : un mois au prix plein, à la suite de la période en cours (DEC-124).
- Niveau inférieur : un mois au prix plein, à la suite de la période en cours (la descente
  prend effet à l'échéance ; rien n'est remboursé). DEC-138 : seulement une fois passés 3 mois
  d'abonnement payé (l'essai gratuit ne compte pas).
- Niveau supérieur : tout de suite, jusqu'à la même échéance ; on paie seulement la
  différence de prix mensuel pour le temps restant (prorata), arrondie au franc supérieur.
  Au renouvellement suivant, le vendeur paie le prix plein du nouveau niveau.
Montants en francs CFA entiers (jamais de flottant).
"""

from dataclasses import dataclass
from datetime import datetime

from apps.accounts.models import SellerProfile
from apps.core.working_time import add_months
from apps.subscriptions.models import Subscription, SubscriptionPlan
from apps.subscriptions.selectors import last_paid_subscription

NEW, RENEW, UPGRADE, DOWNGRADE = "new", "renew", "upgrade", "downgrade"

MIN_COMMITMENT_MONTHS = 3  # DEC-138


@dataclass(frozen=True)
class Quote:
    level: int
    kind: str  # new | renew | upgrade | downgrade
    monthly_price_xof: int
    amount_due_xof: int
    starts_at: datetime | None  # None : dès que le paiement est confirmé
    ends_at: datetime | None  # None : un mois après le début
    # DEC-138 : une descente avant la fin des 3 mois minimum n'est pas proposée.
    allowed: bool = True
    available_from: datetime | None = None


def commitment_ends_at(seller: SellerProfile) -> datetime | None:
    """DEC-138 : fin des 3 mois minimum, comptés depuis le premier mois payé."""
    first = (
        seller.subscriptions.filter(
            status__in=[Subscription.Status.ACTIVE, Subscription.Status.EXPIRED],
            starts_at__isnull=False,
        )
        .order_by("starts_at")
        .values_list("starts_at", flat=True)
        .first()
    )
    return add_months(first, MIN_COMMITMENT_MONTHS) if first else None


def live_subscription(seller: SellerProfile, now: datetime) -> Subscription | None:
    """Période payée en cours (pas encore arrivée à échéance)."""
    current = last_paid_subscription(seller, now)
    return current if current is not None and current.ends_at > now else None


def upgrade_amount(diff_xof: int, now: datetime, ends_at: datetime) -> int:
    """Différence mensuelle × temps restant jusqu'à l'échéance (mois entiers + fraction du
    mois entamé, au prorata des secondes), arrondie au franc supérieur."""
    full_months = 0
    while add_months(now, full_months + 1) <= ends_at:
        full_months += 1
    month_start = add_months(now, full_months)
    month_seconds = int((add_months(now, full_months + 1) - month_start).total_seconds())
    left_seconds = int((ends_at - month_start).total_seconds())
    partial = -((-diff_xof * left_seconds) // month_seconds)  # arrondi supérieur, entier
    return diff_xof * full_months + partial


def quote(seller: SellerProfile, plan: SubscriptionPlan, now: datetime) -> Quote:
    current = live_subscription(seller, now)
    if current is None:
        return Quote(plan.level, NEW, plan.price_xof, plan.price_xof, None, None)
    current_level = current.plan_id
    if plan.level <= current_level:
        kind = RENEW if plan.level == current_level else DOWNGRADE
        commitment = commitment_ends_at(seller) if kind == DOWNGRADE else None
        too_early = commitment is not None and current.ends_at < commitment
        return Quote(
            plan.level,
            kind,
            plan.price_xof,
            plan.price_xof,
            current.ends_at,
            add_months(current.ends_at, 1),
            allowed=not too_early,
            available_from=commitment if too_early else None,
        )
    diff = plan.price_xof - current.plan.price_xof
    amount = upgrade_amount(diff, now, current.ends_at)
    return Quote(plan.level, UPGRADE, plan.price_xof, amount, None, current.ends_at)


def quotes_for(seller: SellerProfile, now: datetime) -> list[dict]:
    """Ce que coûte chaque niveau pour ce vendeur, maintenant (page « Mon abonnement »)."""
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by("level")
    return [quote(seller, plan, now).__dict__ for plan in plans]
