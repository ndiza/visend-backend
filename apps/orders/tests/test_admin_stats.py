"""Accueil admin : évolution des commandes et des ventes, classements du mois."""

from datetime import UTC, datetime

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.catalog.models import Product
from apps.orders.models import Order, OrderItem, OrderStatusEvent

TIMELINE = "/api/v1/admin/stats/timeline"
TOP = "/api/v1/admin/stats/top"
NOW = datetime(2026, 11, 19, 15, 0, tzinfo=UTC)


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(timezone, "now", lambda: NOW)


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def lamp(db):
    return Product.objects.create(
        name="Lampe",
        description="d",
        price_xof=9_000,
        commission_xof=2_000,
        stock_available=10,
        status=Product.Status.PUBLISHED,
    )


def _sold(make_order, product, *, kept, created, paid=None, seller=None, quantity=None):
    kwargs = {"seller": seller} if seller else {}
    order = make_order(status=Order.Status.PAID if paid else Order.Status.NEW, **kwargs)
    Order.objects.filter(pk=order.pk).update(created_at=created)
    OrderItem.objects.create(
        order=order,
        product=product,
        quantity=quantity or max(kept, 1),
        unit_price_xof=product.price_xof,
        unit_commission_xof=product.commission_xof,
        quantity_kept=kept if paid else None,
    )
    if paid:
        event = OrderStatusEvent.objects.create(
            order=order, from_status="delivered", to_status="paid"
        )
        OrderStatusEvent.objects.filter(pk=event.pk).update(created_at=paid)
    return order


@pytest.mark.django_db
def test_timeline_counts_orders_and_paid_sales_per_month(frozen, admin, make_order, product, lamp):
    # Passée en octobre, payée en novembre : comptée en octobre (commandes) et novembre (ventes).
    _sold(
        make_order,
        product,
        kept=2,
        quantity=3,
        created=datetime(2026, 10, 30, tzinfo=UTC),
        paid=datetime(2026, 11, 2, tzinfo=UTC),
    )
    _sold(make_order, lamp, kept=0, created=datetime(2026, 11, 5, tzinfo=UTC))  # non payée

    body = admin.get(TIMELINE, {"scale": "month"}).json()

    assert body["scale"] == "month" and len(body["points"]) == 12
    october, november = body["points"][-2], body["points"][-1]
    assert october == {"start": "2026-10-01", "orders": 1, "paid_orders": 0, "sales_xof": 0}
    # Seuls les 2 produits gardés comptent (sur 3 commandés).
    assert november == {
        "start": "2026-11-01",
        "orders": 1,
        "paid_orders": 1,
        "sales_xof": 2 * product.price_xof,
    }


@pytest.mark.django_db
def test_timeline_scales_and_bad_scale(frozen, admin):
    assert len(admin.get(TIMELINE, {"scale": "day"}).json()["points"]) == 30
    assert admin.get(TIMELINE, {"scale": "year"}).json()["points"][-1]["start"] == "2026-01-01"
    bad = admin.get(TIMELINE, {"scale": "hour"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_scale"


@pytest.mark.django_db
def test_top_products_and_sellers_of_the_month(
    frozen, admin, make_order, make_seller, product, lamp
):
    other = make_seller(full_name="Binta Diallo")
    nov = datetime(2026, 11, 10, tzinfo=UTC)
    _sold(make_order, lamp, kept=3, created=nov, paid=nov, seller=other)  # 27 000
    _sold(make_order, product, kept=1, created=nov, paid=nov)  # 15 000
    _sold(  # payée le mois dernier : ignorée
        make_order,
        product,
        kept=5,
        created=datetime(2026, 10, 1, tzinfo=UTC),
        paid=datetime(2026, 10, 2, tzinfo=UTC),
    )

    body = admin.get(TOP).json()

    assert [(p["name"], p["units"], p["sales_xof"]) for p in body["products"]] == [
        ("Lampe", 3, 27_000),
        ("Montre", 1, 15_000),
    ]
    # Ventes par catégorie : sans catégorie, « Autres ».
    assert body["categories"] == [{"name": "Autres", "sales_xof": 42_000}]
    first = body["sellers"][0]
    assert (first["name"], first["orders"], first["sales_xof"], first["commissions_xof"]) == (
        "Binta Diallo",
        1,
        27_000,
        6_000,
    )


@pytest.mark.django_db
def test_sellers_and_visitors_cannot_read_admin_stats(seller, seller_client, client):
    for url in (TIMELINE, TOP):
        assert seller_client(seller).get(url).status_code == 403
        assert client.get(url).status_code in (401, 403)


@pytest.mark.django_db
def test_sales_by_category(frozen, admin, make_order, product, lamp):
    from apps.catalog.models import Category

    home = Category.objects.get(name="Maison & Cuisine")
    lamp.category = home
    lamp.save()
    nov = datetime(2026, 11, 10, tzinfo=UTC)
    _sold(make_order, lamp, kept=2, created=nov, paid=nov)
    _sold(make_order, product, kept=1, created=nov, paid=nov)

    assert admin.get(TOP).json()["categories"] == [
        {"name": "Maison & Cuisine", "sales_xof": 18_000},
        {"name": "Autres", "sales_xof": 15_000},
    ]
