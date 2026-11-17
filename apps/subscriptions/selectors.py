"""Accès d'un vendeur au catalogue et aux commandes, selon son abonnement et son compte.

Règles appliquées :
- DEC-21 : le seuil de visibilité est le prix du niveau payé.
- DEC-70 : 3 jours de grâce après l'échéance, pendant lesquels le vendeur peut commander.
- DEC-73 : après la grâce, catalogue du dernier niveau payé, sans commande possible.
- DEC-75 : pas de commande tant que l'admin n'a pas validé le compte.
- DEC-80 : un vendeur suspendu ne voit plus le catalogue et ne peut plus commander.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.subscriptions.models import Subscription

GRACE_PERIOD = timedelta(days=3)  # DEC-70

# Abonnements qui ont été payés (une période a démarré).
_PAID_STATUSES = [Subscription.Status.ACTIVE, Subscription.Status.EXPIRED]


@dataclass(frozen=True)
class CatalogAccess:
    """Ce que le vendeur peut voir et faire, à un instant donné."""

    level: int | None
    visibility_threshold_xof: int | None
    subscription_state: str  # "none" | "active" | "grace" | "expired"
    ends_at: datetime | None
    grace_until: datetime | None
    can_order: bool
    reason: str  # "ok" | "no_subscription" | "subscription_expired" | "account_<statut>"


def last_paid_subscription(seller: SellerProfile, now: datetime) -> Subscription | None:
    """Dernière période payée et déjà commencée (le niveau visible en découle, DEC-73)."""
    return (
        seller.subscriptions.filter(
            status__in=_PAID_STATUSES,
            starts_at__isnull=False,
            starts_at__lte=now,
            ends_at__isnull=False,
        )
        .order_by("-ends_at")
        .first()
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
        return CatalogAccess(
            level=None,
            visibility_threshold_xof=None,
            subscription_state="none",
            ends_at=None,
            grace_until=None,
            can_order=False,
            reason="no_subscription",
        )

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
        # Prix figé de l'abonnement payé : c'est « le prix de son niveau » (DEC-21).
        visibility_threshold_xof=subscription.price_xof,
        subscription_state=state,
        ends_at=subscription.ends_at,
        grace_until=grace_until,
        can_order=can_order,
        reason=reason,
    )


RENEWAL_REMINDER_DAYS = 3  # DEC-71


def renewal_reminder(access: CatalogAccess, now: datetime | None = None) -> str | None:
    """DEC-71 : rappel 3 jours avant l'échéance (« soon ») et le jour même (« today »).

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
