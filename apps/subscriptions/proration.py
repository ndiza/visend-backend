"""Changement de niveau en cours de période, comme les autres SaaS (DEC-130).

- Pas d'abonnement en cours (aucun, essai, coupé) : un mois au prix plein, dès maintenant.
- Même niveau : un mois au prix plein, à la suite de la période en cours (DEC-124).
- Niveau inférieur : un mois au prix plein, à la suite de la période en cours (la descente
  prend effet à l'échéance ; rien n'est remboursé).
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
from apps.subscriptions.selectors import last_paid_subscription, latest_paid_period

NEW, RENEW, UPGRADE, DOWNGRADE = "new", "renew", "upgrade", "downgrade"


@dataclass(frozen=True)
class Quote:
    level: int
    kind: str  # new | renew | upgrade | downgrade
    monthly_price_xof: int
    amount_due_xof: int
    starts_at: datetime | None  # None : dès que le paiement est confirmé
    ends_at: datetime | None  # None : un mois après le début
    # DEC-146 : plus de durée minimale (DEC-138 supprimée) ; toujours possible.
    allowed: bool = True
    available_from: datetime | None = None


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
        # B2/H5 : on part de la période payée la plus lointaine, pas forcément « current »
        # (qui peut être une période plus ancienne si la suivante, déjà payée, commence dans
        # le futur) — sinon un second renouvellement le même jour recrée la même période.
        anchor = latest_paid_period(seller)
        anchor_ends_at = anchor.ends_at if anchor is not None else current.ends_at
        return Quote(
            plan.level,
            kind,
            plan.price_xof,
            plan.price_xof,
            anchor_ends_at,
            add_months(anchor_ends_at, 1),
        )
    diff = plan.price_xof - current.plan.price_xof
    amount = upgrade_amount(diff, now, current.ends_at)
    return Quote(plan.level, UPGRADE, plan.price_xof, amount, None, current.ends_at)


def quotes_for(seller: SellerProfile, now: datetime) -> list[dict]:
    """Ce que coûte chaque niveau pour ce vendeur, maintenant (page « Mon abonnement »)."""
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by("level")
    return [quote(seller, plan, now).__dict__ for plan in plans]
