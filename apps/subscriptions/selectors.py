"""Accès d'un vendeur au catalogue et aux commandes, selon son abonnement et son compte.

Règles appliquées :
- DEC-136 (remplace DEC-21) : chaque niveau voit les commissions strictement inférieures à
  son seuil (`SubscriptionPlan.commission_below_xof`) ; seuil vide = aucune limite.
- DEC-120 (remplace la grâce de DEC-70) : l'abonnement est coupé le jour de l'échéance.
- DEC-73 : après l'échéance, catalogue du dernier niveau payé, sans commande possible.
- DEC-119 : essai gratuit au niveau 1 dès l'inscription, terminé dès la première commande.
- DEC-137 : pendant l'essai, seuls les produits cochés « visibles pendant l'essai ».
- DEC-75 : pas de commande tant que l'admin n'a pas validé le compte.
- DEC-80 : un vendeur suspendu ne voit plus le catalogue et ne peut plus commander.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.subscriptions.models import Subscription, SubscriptionPlan

# DEC-120 : plus de délai de grâce (DEC-70 remplacée). L'état « grace » n'apparaît donc plus.
# DEC-145 (remplace DEC-120) : 5 jours après l'échéance pour payer, puis coupure.
GRACE_PERIOD = timedelta(days=5)

TRIAL_LEVEL = 1  # DEC-119

# Abonnements qui ont été payés (une période a démarré).
_PAID_STATUSES = [Subscription.Status.ACTIVE, Subscription.Status.EXPIRED]


@dataclass(frozen=True)
class CatalogAccess:
    """Ce que le vendeur peut voir et faire, à un instant donné."""

    level: int | None
    # Commission maximale exclue (DEC-136). None : aucune limite (si level) ou aucun accès.
    commission_below_xof: int | None
    subscription_state: str  # "none" | "trial" | "active" | "grace" | "expired"
    ends_at: datetime | None
    grace_until: datetime | None
    can_order: bool
    # "ok" | "no_subscription" | "trial_used" | "subscription_expired" | "account_<statut>"
    reason: str
    # DEC-136 : niveau sans limite de commission (niveaux 3 et 4).
    unlimited: bool = False
    # DEC-137 : essai gratuit, seuls les produits cochés par l'admin.
    trial_only: bool = False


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


def latest_paid_period(seller: SellerProfile) -> Subscription | None:
    """Période payée dont l'échéance (`ends_at`) est la plus lointaine, qu'elle ait déjà
    commencé ou non (H5, B2/I1). Sert à ancrer un nouveau renouvellement (webhook, admin « à
    la suite », devis) sur la vraie prochaine échéance, même quand une période est déjà
    payée en avance pour le même jour. Ne sert jamais à déterminer l'accès au catalogue ou le
    niveau courant : pour cela, voir `last_paid_subscription`."""
    return (
        seller.subscriptions.select_related("plan")
        .filter(status__in=_PAID_STATUSES, ends_at__isnull=False)
        .order_by("-ends_at", "-starts_at")
        .first()
    )


def has_paid_period_starting_from(seller: SellerProfile, from_when: datetime) -> bool:
    """Vrai si une période payée commence à `from_when` ou après (I1) : le rappel d'échéance
    ne doit pas s'afficher ni s'envoyer si le renouvellement suivant est déjà payé, même s'il
    commence dans le futur."""
    return seller.subscriptions.filter(status__in=_PAID_STATUSES, starts_at__gte=from_when).exists()


def plan_covers(plan: SubscriptionPlan, commission_xof: int) -> bool:
    """DEC-136 : le niveau voit cette commission (strictement sous son seuil, ou sans seuil)."""
    return plan.commission_below_xof is None or commission_xof < plan.commission_below_xof


def level_for_commission(commission_xof: int, plans=None) -> int | None:
    """Plus petit niveau actif qui voit un produit de cette commission (DEC-136)."""
    plans = plans if plans is not None else SubscriptionPlan.objects.filter(is_active=True)
    for plan in sorted(plans, key=lambda p: p.level):
        if plan_covers(plan, commission_xof):
            return plan.level
    return None


def trial_used(seller: SellerProfile) -> bool:
    """DEC-119 : l'essai est utilisé dès la première commande. DEC-129 : une commande
    annulée ne compte pas (le vendeur retrouve son essai)."""
    return seller.orders.exclude(status="cancelled").exists()


def _trial_access(seller: SellerProfile) -> CatalogAccess:
    """DEC-144 (remplace DEC-119) : plus d'essai gratuit. Sans abonnement payé, le vendeur
    ne voit aucun produit et ne peut pas commander."""
    return _no_access("no_subscription")


def _no_access(reason: str) -> CatalogAccess:
    return CatalogAccess(
        level=None,
        commission_below_xof=None,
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
            commission_below_xof=None,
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
        # DEC-136 : le seuil vient du niveau, jamais du prix payé de l'abonnement.
        commission_below_xof=subscription.plan.commission_below_xof,
        subscription_state=state,
        ends_at=subscription.ends_at,
        grace_until=grace_until,
        can_order=can_order,
        reason=reason,
        unlimited=subscription.plan.commission_below_xof is None,
    )


RENEWAL_REMINDER_DAYS = 5  # DEC-145 (remplace les 2 jours de DEC-120)


def renewal_reminder(
    seller: SellerProfile, access: CatalogAccess, now: datetime | None = None
) -> str | None:
    """DEC-145 : rappel 5 jours avant l'échéance (« soon ») et le jour même (« today »).

    Compté en jours du calendrier local. Rien pendant la grâce ou après (autres bannières).
    I1/B2 : rien non plus si une période payée commence déjà à cette échéance ou après
    (sinon le rappel pousse vers le double paiement B2) — même règle pour la bannière
    (`SellerAccessView`) et l'e-mail (`send_renewal_reminders`), via ce seul endroit.
    """
    if access.subscription_state != "active" or access.ends_at is None:
        return None
    today = timezone.localdate(now or timezone.now())
    days_left = (timezone.localdate(access.ends_at) - today).days
    if days_left == 0:
        kind = "today"
    elif 0 < days_left <= RENEWAL_REMINDER_DAYS:
        kind = "soon"
    else:
        return None
    if has_paid_period_starting_from(seller, access.ends_at):
        return None
    return kind
