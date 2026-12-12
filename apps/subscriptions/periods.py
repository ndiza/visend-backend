"""Changement de niveau d'abonnement (DEC-161, DEC-165 (1)).

Remplace `apps.subscriptions.proration`.

Règle unique, utilisée à la fois par le paiement en ligne et par l'admin :

- Aucune période payée en cours (jamais abonné, ou coupé plus de 5 jours après l'échéance,
  DEC-145) : un mois au prix plein, dès maintenant (``new``).
- Période en cours, même niveau : renouvellement enchaîné à la fin de la période payée la
  plus lointaine (DEC-124, inchangé) (``renew``).
- Période en cours, niveau différent : prix plein du nouveau niveau, effet immédiat ;
  **toutes** les périodes payées non terminées de l'ancien niveau (en cours et payées
  d'avance) sont remplacées, sans remboursement (``upgrade``/``downgrade``, DEC-165-1,
  QB-1 tranchée par l'option (a)).

Montants en francs CFA entiers (jamais de flottant).
"""

from dataclasses import dataclass, field
from datetime import datetime

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.core.working_time import add_months
from apps.subscriptions.models import Subscription, SubscriptionPlan
from apps.subscriptions.selectors import (
    _PAID_STATUSES,
    GRACE_PERIOD,
    last_paid_subscription,
    latest_paid_period,
)

NEW, RENEW, UPGRADE, DOWNGRADE = "new", "renew", "upgrade", "downgrade"


@dataclass(frozen=True)
class PeriodPlan:
    kind: str  # new | renew | upgrade | downgrade
    starts_at: datetime
    ends_at: datetime
    replaces: list = field(default_factory=list)  # list[Subscription], périodes perdues


@dataclass(frozen=True)
class Quote:
    level: int
    kind: str
    monthly_price_xof: int
    amount_due_xof: int
    starts_at: datetime | None  # None : dès que le paiement est confirmé
    ends_at: datetime | None
    current_level: int | None = None
    lost_until: datetime | None = None  # fin de la période payée la plus lointaine, perdue
    # DEC-146 : plus de durée minimale (DEC-138 supprimée) ; toujours possible.
    allowed: bool = True
    available_from: datetime | None = None


def current_for_planning(
    seller: SellerProfile, now: datetime, *, grace_counts_as_current: bool = False
) -> Subscription | None:
    """Dernière période payée, utilisable pour planifier un renouvellement ou un changement de
    niveau. ``None`` : jamais abonné, ou période arrivée à échéance (coupé, ou — hors
    ``grace_counts_as_current`` — simplement en grâce).

    B1 (relecture 2/3) : la grâce ne compte comme « en cours » que pour l'admin
    (``start="after_current"``, DEC-145 : « à la suite » continue de s'ancrer sur l'échéance
    passée). Le devis et le paiement en ligne gardent le comportement d'origine — période en
    cours seulement si ``ends_at > now`` ; pendant la grâce, un renouvellement en ligne
    démarre le jour du paiement, comme s'il n'y avait pas de période en cours."""
    current = last_paid_subscription(seller, now)
    if current is None:
        return None
    if grace_counts_as_current:
        return current if current.ends_at + GRACE_PERIOD >= now else None
    return current if current.ends_at > now else None


def plan_period(
    seller: SellerProfile,
    plan: SubscriptionPlan,
    now: datetime,
    *,
    months: int = 1,
    chain_same_level: bool = True,
    grace_counts_as_current: bool = False,
) -> PeriodPlan:
    current = current_for_planning(seller, now, grace_counts_as_current=grace_counts_as_current)
    if current is None:
        return PeriodPlan(NEW, now, add_months(now, months), [])
    if plan.level == current.plan_id:
        starts_at = now
        if chain_same_level:
            # B2/H5 : ancré sur la période payée la plus lointaine, pas forcément « current »
            # (déjà payée en avance pour le même niveau).
            anchor = latest_paid_period(seller) or current
            starts_at = anchor.ends_at
        return PeriodPlan(RENEW, starts_at, add_months(starts_at, months), [])
    kind = UPGRADE if plan.level > current.plan_id else DOWNGRADE
    # DEC-165-1 : toutes les périodes payées non terminées de l'ancien niveau sont perdues, y
    # compris un mois déjà payé d'avance au même ancien niveau.
    replaces = list(seller.subscriptions.filter(status__in=_PAID_STATUSES, ends_at__gt=now))
    return PeriodPlan(kind, now, add_months(now, months), replaces)


def apply_period(
    seller: SellerProfile,
    plan: SubscriptionPlan,
    period: PeriodPlan,
    *,
    price_xof: int,
    now: datetime,
    subscription: Subscription | None = None,
) -> Subscription:
    """Applique le plan : à appeler dans la transaction de l'appelant, vendeur verrouillé
    (``select_for_update``).

    ``subscription`` : période déjà créée « en attente » (paiement en ligne), activée en
    place plutôt que recréée (son paiement la référence déjà)."""
    replaced_ids: list[int] = []
    before_level = None
    before_paid_until = None
    if period.replaces:
        furthest = max(period.replaces, key=lambda s: s.ends_at)
        before_level = furthest.plan_id
        before_paid_until = furthest.ends_at
        for old in period.replaces:
            old.status = Subscription.Status.REPLACED
            old.replaced_at = now
            old.save(update_fields=["status", "replaced_at", "updated_at"])
            replaced_ids.append(old.pk)
    # Un seul abonnement « actif » à la fois (régression pré-existante) : toute période encore
    # active (renouvellement, pas un changement de niveau) garde son historique de paiement,
    # mais cesse d'être « la » période active dès qu'une nouvelle est créée.
    Subscription.objects.filter(seller=seller, status=Subscription.Status.ACTIVE).update(
        status=Subscription.Status.EXPIRED
    )
    if subscription is not None:
        subscription.plan = plan
        subscription.price_xof = price_xof
        subscription.starts_at = period.starts_at
        subscription.ends_at = period.ends_at
        subscription.status = Subscription.Status.ACTIVE
        subscription.save(
            update_fields=["plan", "price_xof", "starts_at", "ends_at", "status", "updated_at"]
        )
    else:
        subscription = Subscription.objects.create(
            seller=seller,
            plan=plan,
            price_xof=price_xof,
            starts_at=period.starts_at,
            ends_at=period.ends_at,
            status=Subscription.Status.ACTIVE,
        )
    if replaced_ids:
        record(
            None,
            "subscription.level_changed",
            seller,
            before={"level": before_level, "paid_until": before_paid_until.isoformat()},
            after={
                "level": plan.level,
                "starts_at": period.starts_at.isoformat(),
                "ends_at": period.ends_at.isoformat(),
                "amount_xof": price_xof,
                "replaced": replaced_ids,
            },
        )
    return subscription


def quote(seller: SellerProfile, plan: SubscriptionPlan, now: datetime) -> Quote:
    """Ce que coûterait ce niveau pour ce vendeur, maintenant. Toujours le prix plein."""
    current = current_for_planning(seller, now)
    if current is None:
        return Quote(plan.level, NEW, plan.price_xof, plan.price_xof, None, None)
    current_level = current.plan_id
    if plan.level == current_level:
        anchor = latest_paid_period(seller) or current
        starts_at = anchor.ends_at
        return Quote(
            plan.level,
            RENEW,
            plan.price_xof,
            plan.price_xof,
            starts_at,
            add_months(starts_at, 1),
            current_level=current_level,
        )
    kind = UPGRADE if plan.level > current_level else DOWNGRADE
    replaces = list(seller.subscriptions.filter(status__in=_PAID_STATUSES, ends_at__gt=now))
    lost_until = max((s.ends_at for s in replaces), default=None)
    return Quote(
        plan.level,
        kind,
        plan.price_xof,
        plan.price_xof,
        now,
        add_months(now, 1),
        current_level=current_level,
        lost_until=lost_until,
    )


def quotes_for(seller: SellerProfile, now: datetime) -> list[dict]:
    """Ce que coûte chaque niveau pour ce vendeur, maintenant (page « Mon abonnement »)."""
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by("level")
    return [quote(seller, plan, now).__dict__ for plan in plans]
