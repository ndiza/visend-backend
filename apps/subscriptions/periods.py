"""Changement de niveau d'abonnement (DEC-168, reprend DEC-130 ; remplace DEC-161 et le point
(1) de DEC-165).

Remplace `apps.subscriptions.proration` (DEC-130, historique) via les mêmes formules.

Règle unique, utilisée à la fois par le paiement en ligne et par l'admin :

- Aucune période payée en cours (jamais abonné, ou coupé plus de 5 jours après l'échéance,
  DEC-145) : un mois au prix plein, dès maintenant (``new``).
- Période en cours, même niveau : renouvellement enchaîné à la fin de la période payée la
  plus lointaine (DEC-124, inchangé) (``renew``).
- Période en cours, niveau supérieur : effet immédiat, jusqu'à la même échéance (celle de la
  période payée la plus lointaine, avance comprise) ; seule la **différence** de prix mensuel
  pour le temps restant est due (prorata, arrondie au franc supérieur). Si une ou plusieurs
  périodes étaient déjà payées d'avance — au même niveau, ou à un niveau différent (ex. une
  descente déjà programmée) —, elles sont absorbées dans une seule période au nouveau niveau,
  jusqu'à la même échéance finale : **aucune période n'est perdue** (``upgrade``, détail
  PROPOSITION de DEC-168). Le montant est calculé **période par période** (chacune a son
  propre temps restant et son propre ancien prix), sommé puis arrondi au franc supérieur une
  seule fois sur le total (jamais période par période, pour ne pas sur-facturer par arrondis
  cumulés) — relecture du 12/12 (bloquant 1) : une seule différence sur toute la durée
  sous-facturait une montée qui absorbe une descente déjà programmée (prix plus bas).
- Période en cours, niveau inférieur : le niveau actuel est gardé jusqu'à la fin de la période
  payée la plus lointaine ; le nouveau niveau, moins cher, commence alors pour un mois au prix
  plein. Rien n'est remplacé, rien n'est perdu (``downgrade``).

Montants en francs CFA entiers (jamais de flottant).
"""

import math
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction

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
    # Périodes de l'ancien niveau absorbées dans cette nouvelle période (statut `replaced`) ;
    # seule une montée en a (DEC-168) : rien n'est perdu, elles couvrent la même durée au
    # nouveau niveau.
    replaces: list = field(default_factory=list)


@dataclass(frozen=True)
class Quote:
    level: int
    kind: str
    monthly_price_xof: int
    amount_due_xof: int
    starts_at: datetime | None  # None : dès que le paiement est confirmé
    ends_at: datetime | None
    current_level: int | None = None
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


def _absorbed_periods(seller: SellerProfile, now: datetime) -> list[Subscription]:
    """Périodes payées non terminées (en cours, ou déjà payées d'avance à n'importe quel
    niveau), triées par échéance : ce qu'une montée absorbe (DEC-168). ``select_related`` le
    plan de chacune : leur prix sert au calcul période par période."""
    return list(
        seller.subscriptions.filter(status__in=_PAID_STATUSES, ends_at__gt=now)
        .select_related("plan")
        .order_by("starts_at")
    )


def _raw_amount(diff_xof: int, start: datetime, end: datetime) -> Fraction:
    """Différence mensuelle × temps entre ``start`` et ``end`` (mois entiers + fraction du
    mois entamé, au prorata des secondes, ancré sur ``start``), **non arrondie** (valeur
    exacte, pour pouvoir sommer plusieurs segments avant d'arrondir une seule fois)."""
    full_months = 0
    while add_months(start, full_months + 1) <= end:
        full_months += 1
    month_start = add_months(start, full_months)
    month_seconds = int((add_months(start, full_months + 1) - month_start).total_seconds())
    left_seconds = int((end - month_start).total_seconds())
    return Fraction(diff_xof) * full_months + Fraction(diff_xof * left_seconds, month_seconds)


def upgrade_amount(diff_xof: int, now: datetime, ends_at: datetime) -> int:
    """Différence mensuelle × temps restant jusqu'à l'échéance, arrondie au franc supérieur
    (DEC-168, reprend DEC-130). Un seul segment, à un seul prix : utilisé pour une montée qui
    n'absorbe qu'une seule période (ou plusieurs, au même prix). Pour une montée qui absorbe
    des périodes à des prix différents (ex. une descente déjà programmée), voir
    ``upgrade_amount_for_periods``."""
    return math.ceil(_raw_amount(diff_xof, now, ends_at))


def upgrade_amount_for_periods(
    new_price_xof: int, periods: list[Subscription], now: datetime
) -> int:
    """DEC-168 (relecture du 12/12, bloquant 1) : une montée peut absorber plusieurs périodes
    payées non terminées, chacune à son propre prix (ex. la période en cours, et une descente
    déjà programmée après). La différence due est calculée **période par période**, sur son
    propre temps restant (``max(now, période.starts_at)`` → ``période.ends_at``), avec la
    même méthode que ``upgrade_amount`` ; les montants exacts (non arrondis) de chaque période
    sont sommés, puis le total est arrondi au franc supérieur **une seule fois** (jamais
    période par période, pour ne pas sur-facturer par arrondis cumulés)."""
    total = Fraction(0)
    for period in periods:
        start = max(now, period.starts_at)
        if start >= period.ends_at:
            continue
        diff = new_price_xof - period.plan.price_xof
        total += _raw_amount(diff, start, period.ends_at)
    return math.ceil(total)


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
    if plan.level > current.plan_id:
        # DEC-168 : montée immédiate jusqu'à la même échéance, avance comprise — toutes les
        # périodes payées non terminées sont absorbées (aucune perdue), même à des niveaux
        # différents (ex. une descente déjà programmée).
        anchor = latest_paid_period(seller) or current
        replaces = _absorbed_periods(seller, now)
        return PeriodPlan(UPGRADE, now, anchor.ends_at, replaces)
    # DEC-168 : descente à la fin de la période déjà payée la plus lointaine ; le niveau actuel
    # est gardé jusque-là, rien n'est remplacé ni perdu.
    anchor = latest_paid_period(seller) or current
    starts_at = anchor.ends_at
    return PeriodPlan(DOWNGRADE, starts_at, add_months(starts_at, months), [])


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
    """Ce que coûterait ce niveau pour ce vendeur, maintenant (DEC-168)."""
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
    anchor = latest_paid_period(seller) or current
    if plan.level > current_level:
        # DEC-168 (relecture du 12/12, bloquant 1) : période par période, pas une seule
        # différence sur toute la durée (sous-facturerait une descente déjà programmée).
        amount = upgrade_amount_for_periods(plan.price_xof, _absorbed_periods(seller, now), now)
        return Quote(
            plan.level,
            UPGRADE,
            plan.price_xof,
            amount,
            now,
            anchor.ends_at,
            current_level=current_level,
        )
    starts_at = anchor.ends_at
    return Quote(
        plan.level,
        DOWNGRADE,
        plan.price_xof,
        plan.price_xof,
        starts_at,
        add_months(starts_at, 1),
        current_level=current_level,
    )


def quotes_for(seller: SellerProfile, now: datetime) -> list[dict]:
    """Ce que coûte chaque niveau pour ce vendeur, maintenant (page « Mon abonnement »)."""
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by("level")
    return [quote(seller, plan, now).__dict__ for plan in plans]
