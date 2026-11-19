"""Statistiques de l'accueil admin : évolution et classements (lecture seule).

Même règle que le chiffre d'affaires du mois (finance.month_finance, DEC-105) : une commande
compte dans la période où elle est passée à « Payée », et seuls les produits gardés comptent.
"""

from collections import defaultdict
from datetime import datetime

from django.db.models import Min
from django.utils import timezone

from apps.core.periods import TIMELINE_SCALES, period_of, period_starts
from apps.orders.finance import _month_bounds
from apps.orders.models import Order, OrderItem, OrderStatusEvent


def _paid_at(since: datetime, until: datetime | None = None) -> dict[int, datetime]:
    """Commande -> date de son passage à « Payée » (le premier, s'il y en a eu plusieurs)."""
    events = OrderStatusEvent.objects.filter(to_status=Order.Status.PAID, created_at__gte=since)
    if until is not None:
        events = events.filter(created_at__lt=until)
    return dict(
        events.values("order_id").annotate(at=Min("created_at")).values_list("order_id", "at")
    )


def admin_timeline(scale: str, now: datetime | None = None) -> list[dict]:
    """Par période : commandes passées, commandes payées, ventes de produits payées (XOF)."""
    _, count = TIMELINE_SCALES[scale]
    starts = period_starts(scale, count, now or timezone.now())
    first = starts[0]
    keys = [s.date() for s in starts]
    created = defaultdict(int)
    for at in Order.objects.filter(created_at__gte=first).values_list("created_at", flat=True):
        created[period_of(scale, at).date()] += 1

    paid_at = _paid_at(first)
    paid = defaultdict(int)
    sales = defaultdict(int)
    for at in paid_at.values():
        paid[period_of(scale, at).date()] += 1
    items = OrderItem.objects.filter(order_id__in=paid_at, quantity_kept__gt=0).values_list(
        "order_id", "unit_price_xof", "quantity_kept"
    )
    for order_id, price, kept in items:
        sales[period_of(scale, paid_at[order_id]).date()] += price * kept

    return [
        {
            "start": key.isoformat(),
            "orders": created[key],
            "paid_orders": paid[key],
            "sales_xof": sales[key],
        }
        for key in keys
    ]


def admin_top(now: datetime | None = None, limit: int = 5) -> dict:
    """Produits, vendeurs et catégories du mois en cours (commandes payées)."""
    start, end = _month_bounds(now or timezone.now())
    paid_at = _paid_at(start, end)
    items = OrderItem.objects.filter(order_id__in=paid_at, quantity_kept__gt=0).select_related(
        "product__category", "order__seller"
    )
    products: dict[int, dict] = {}
    categories: dict[str, int] = defaultdict(int)
    sellers: dict[int, dict] = {}
    for item in items:
        kept = item.quantity_kept
        p = products.setdefault(
            item.product_id,
            {
                "id": str(item.product.public_id),
                "name": item.product.name,
                "units": 0,
                "sales_xof": 0,
            },
        )
        p["units"] += kept
        p["sales_xof"] += item.unit_price_xof * kept
        # DEC-114 : rayon du produit, « Autres » sans catégorie.
        category = item.product.category.name if item.product.category else "Autres"
        categories[category] += item.unit_price_xof * kept
        seller = item.order.seller
        s = sellers.setdefault(
            seller.pk,
            {
                "id": str(seller.public_id),
                "name": seller.full_name,
                "orders": set(),
                "sales_xof": 0,
                "commissions_xof": 0,
            },
        )
        s["orders"].add(item.order_id)
        s["sales_xof"] += item.unit_price_xof * kept
        s["commissions_xof"] += item.unit_commission_xof * kept

    top_products = sorted(products.values(), key=lambda p: (-p["sales_xof"], p["name"]))[:limit]
    top_sellers = sorted(
        ({**s, "orders": len(s["orders"])} for s in sellers.values()),
        key=lambda s: (-s["sales_xof"], s["name"]),
    )[:limit]
    by_category = [
        {"name": name, "sales_xof": amount}
        for name, amount in sorted(categories.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {"products": top_products, "sellers": top_sellers, "categories": by_category}
