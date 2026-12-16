"""Chiffre d'affaires et marge du mois (DEC-105, DEC-106). Montants entiers en XOF.

Une commande compte dans le mois où elle est passée à « Payée » (espèces remises à Dakar,
paiement confirmé hors de Dakar). Seuls les produits gardés par le client comptent.
"""

from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from apps.commissions.models import Commission
from apps.logistics.models import DeliveryAttempt
from apps.orders.models import Order, OrderItem, OrderStatusEvent
from apps.subscriptions.models import SubscriptionPayment


@dataclass
class MonthFinance:
    sales_xof: int  # ventes de produits payées (produits gardés)
    subscriptions_xof: int  # abonnements encaissés
    transport_xof: int  # transport encaissé hors de Dakar : reversé, pas un revenu VISEND
    margin_xof: int | None  # None si un prix d'achat manque : jamais de marge fausse
    # DEC-109, DEC-173 : refus total hors de Dakar, aller-retour payé par Access Digital
    # Groupe (2 × tarif), compté le mois du refus, toujours (plus de distinction 3 premiers
    # mois / après depuis DEC-173).
    return_costs_xof: int = 0
    # DEC-109 : retenues prises sur les commissions créées dans le mois (DEC-126).
    deductions_recovered_xof: int = 0
    missing_purchase_price: list[str] = field(default_factory=list)


def _month_bounds(now: datetime) -> tuple[datetime, datetime]:
    local = timezone.localtime(now)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    return start, end


def month_finance(now: datetime | None = None) -> MonthFinance:
    start, end = _month_bounds(now or timezone.now())
    paid_order_ids = (
        OrderStatusEvent.objects.filter(
            to_status=Order.Status.PAID, created_at__gte=start, created_at__lt=end
        )
        .values_list("order_id", flat=True)
        .distinct()
    )
    items = OrderItem.objects.filter(
        order_id__in=paid_order_ids, quantity_kept__gt=0
    ).select_related("product")

    sales = margin = 0
    missing: set[str] = set()
    for item in items:
        kept = item.quantity_kept
        sales += item.unit_price_xof * kept
        if item.unit_purchase_price_xof is None:
            missing.add(item.product.name)
            continue
        # DEC-106 : prix de vente − prix d'achat − commission, par exemplaire gardé et payé.
        margin += (
            item.unit_price_xof - item.unit_purchase_price_xof - item.unit_commission_xof
        ) * kept

    transport = sum(
        # DEC-134 : la livraison est payée par le client, dans Dakar comme ailleurs.
        Order.objects.filter(pk__in=paid_order_ids).values_list("transport_fee_xof", flat=True)
    )
    subscriptions = sum(
        SubscriptionPayment.objects.filter(
            status="succeeded", paid_at__gte=start, paid_at__lt=end
        ).values_list("amount_xof", flat=True)
    )
    refused_ids = (
        DeliveryAttempt.objects.filter(
            outcome=DeliveryAttempt.Outcome.REFUSED, created_at__gte=start, created_at__lt=end
        )
        .values_list("order_id", flat=True)
        .distinct()
    )
    return_costs = sum(
        2 * fee
        for fee in Order.objects.filter(pk__in=refused_ids, is_dakar=False).values_list(
            "transport_fee_xof", flat=True
        )
    )
    deductions = sum(
        Commission.objects.filter(created_at__gte=start, created_at__lt=end).values_list(
            "deducted_xof", flat=True
        )
    )
    return MonthFinance(
        sales_xof=sales,
        subscriptions_xof=subscriptions,
        transport_xof=transport,
        margin_xof=None if missing else margin,
        return_costs_xof=return_costs,
        deductions_recovered_xof=deductions,
        missing_purchase_price=sorted(missing),
    )
