"""Accès d'un vendeur au catalogue et aux commandes, selon son abonnement et son compte.

Règles appliquées :
- DEC-21 : le seuil de visibilité est le prix du niveau payé.
- DEC-120 (remplace la grâce de DEC-70) : l'abonnement est coupé le jour de l'échéance.
- DEC-73 : après l'échéance, catalogue du dernier niveau payé, sans commande possible.
- DEC-119 : essai gratuit au niveau 1 dès l'inscription, terminé dès la première commande.
- DEC-121 : au niveau le plus haut, aucune limite de commission.
- DEC-75 : pas de commande tant que l'admin n'a pas validé le compte.
- DEC-80 : un vendeur suspendu ne voit plus le catalogue et ne peut plus commander.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.subscriptions.models import Subscription, SubscriptionPlan

# DEC-120 : plus de délai de grâce (DEC-70 remplacée). L'état « grace » n'apparaît donc plus.
GRACE_PERIOD = timedelta(0)

TRIAL_LEVEL = 1  # DEC-119

# Abonnements qui ont été payés (une période a démarré).
_PAID_STATUSES = [Subscription.Status.ACTIVE, Subscription.Status.EXPIRED]


@dataclass(frozen=True)
class CatalogAccess:
    """Ce que le vendeur peut voir et faire, à un instant donné."""

    level: int | None
    visibility_threshold_xof: int | None
    subscription_state: str  # "none" | "trial" | "active" | "grace" | "expired"
    ends_at: datetime | None
    grace_until: datetime | None
    can_order: bool
    # "ok" | "no_subscription" | "trial_used" | "subscription_expired" | "account_<statut>"
    reason: str
    # DEC-121 : au niveau le plus haut, toutes les commissions (même au-delà de son prix).
    unlimited: bool = False


def last_paid_subscription(seller: SellerProfile, now: datetime) -> Subscription | None:
    """Dernière période payée et déjà commencée (le niveau visible en découle, DEC-73)."""
    return (
        seller.subscriptions.select_related("plan")
        .filter(
            status__in=_PAID_STATUSES,
            starts_at__isnull=False,
            starts_at__lte=now,
            ends_at__isnull=False,
        )
        # Montée de niveau (DEC-130) : même échéance que la période remplacée, la plus
        # récente l'emporte.
        .order_by("-ends_at", "-starts_at")
        .first()
    )


def top_level() -> int | None:
    """Niveau le plus haut proposé (DEC-121 : pas de limite de commission à ce niveau)."""
    plan = SubscriptionPlan.objects.filter(is_active=True).order_by("-level").first()
    return plan.level if plan else None


def trial_used(seller: SellerProfile) -> bool:
    """DEC-119 : l'essai est utilisé dès la première commande. DEC-129 : une commande
    annulée ne compte pas (le vendeur retrouve son essai)."""
    return seller.orders.exclude(status="cancelled").exists()


def _trial_access(seller: SellerProfile) -> CatalogAccess:
    """DEC-119 : sans abonnement payé, essai au niveau 1 jusqu'à la première commande."""
    if seller.subscriptions.filter(status__in=_PAID_STATUSES).exists():
        return _no_access("no_subscription")
    if trial_used(seller):
        return _no_access("trial_used")
    plan = SubscriptionPlan.objects.filter(level=TRIAL_LEVEL, is_active=True).first()
    if plan is None:
        return _no_access("no_subscription")
    approved = seller.status == SellerProfile.Status.APPROVED
    return CatalogAccess(
        level=plan.level,
        visibility_threshold_xof=plan.price_xof,
        subscription_state="trial",
        ends_at=None,
        grace_until=None,
        can_order=approved,
        reason="ok" if approved else f"account_{seller.status}",
    )


def _no_access(reason: str) -> CatalogAccess:
    return CatalogAccess(
        level=None,
        visibility_threshold_xof=None,
        subscription_state="none",
        ends_at=None,
        grace_until=None,
        can_order=False,
        reason=reason,
    )


def _state(subscription: Subscription, now: datetime) -> str:
    if now <= subscription.ends_at:
        return "active"
    if now <= subscription.ends_at + GRACE_PERIOD:
        return "grace"
    return "expired"


def catalog_access_for(seller: SellerProfile, now: datetime | None = None) -> CatalogAccess:
    now = now or timezone.now()
    subscription = last_paid_subscription(seller, now)

    # DEC-80 : un vendeur suspendu ne voit plus le catalogue et ne peut plus commander.
    if seller.status == SellerProfile.Status.SUSPENDED:
        return CatalogAccess(
            level=None,
            visibility_threshold_xof=None,
            subscription_state=_state(subscription, now) if subscription else "none",
            ends_at=subscription.ends_at if subscription else None,
            grace_until=subscription.ends_at + GRACE_PERIOD if subscription else None,
            can_order=False,
            reason="account_suspended",
        )

    if subscription is None:
        return _trial_access(seller)

    grace_until = subscription.ends_at + GRACE_PERIOD
    state = _state(subscription, now)

    if state == "expired":
        can_order, reason = False, "subscription_expired"
    elif seller.status != SellerProfile.Status.APPROVED:
        can_order, reason = False, f"account_{seller.status}"
    else:
        can_order, reason = True, "ok"

    return CatalogAccess(
        level=subscription.plan_id,
        # DEC-21 : le seuil est le prix MENSUEL du niveau. Le prix payé de l'abonnement couvre
        # parfois plusieurs mois (activation manuelle) : il ne doit jamais servir de seuil.
        visibility_threshold_xof=subscription.plan.price_xof,
        subscription_state=state,
        ends_at=subscription.ends_at,
        grace_until=grace_until,
        can_order=can_order,
        reason=reason,
        unlimited=subscription.plan_id == top_level(),
    )


RENEWAL_REMINDER_DAYS = 2  # DEC-120 (remplace les 3 jours de DEC-71)


def renewal_reminder(access: CatalogAccess, now: datetime | None = None) -> str | None:
    """DEC-120 : rappel 2 jours avant la coupure (« soon ») et le jour même (« today »).

    Compté en jours du calendrier local. Rien pendant la grâce ou après (autres bannières).
    """
    if access.subscription_state != "active" or access.ends_at is None:
        return None
    today = timezone.localdate(now or timezone.now())
    days_left = (timezone.localdate(access.ends_at) - today).days
    if days_left == 0:
        return "today"
    if 0 < days_left <= RENEWAL_REMINDER_DAYS:
        return "soon"
    return None
