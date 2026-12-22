"""Indicateurs admin et vendeur (DEC-103), relance produit manquant après 24 h (DEC-100)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.logistics.models import DeliveryAttempt
from apps.orders.models import OrderStatusEvent


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def _attempt(order, outcome):
    DeliveryAttempt.objects.create(order=order, outcome=outcome)


def test_orders_waiting_for_the_seller_for_more_than_24h_are_listed(admin, make_order):
    old = make_order(status="awaiting_seller", customer_name="Ancienne")
    fresh = make_order(status="awaiting_seller", customer_name="Récente")
    OrderStatusEvent.objects.create(order=old, from_status="preparing", to_status="awaiting_seller")
    OrderStatusEvent.objects.create(
        order=fresh, from_status="preparing", to_status="awaiting_seller"
    )
    OrderStatusEvent.objects.filter(order=old).update(
        created_at=timezone.now() - timedelta(hours=25)
    )

    body = admin.get("/api/v1/admin/indicators").json()
    dashboard = admin.get("/api/v1/admin/dashboard").json()

    assert [o["customer_name"] for o in body["awaiting_seller"]] == ["Ancienne"]
    assert body["awaiting_seller"][0]["code"] == old.code
    assert dashboard["awaiting_seller_overdue"] == 1


def test_today_by_status_lowest_stock_and_refusal_rates(admin, make_order, product, seller):
    make_order(status="new")
    make_order(status="new")
    refused = make_order(status="delivery_failed")
    _attempt(refused, "refused")
    delivered = make_order(status="paid")
    _attempt(delivered, "delivered")

    body = admin.get("/api/v1/admin/indicators").json()

    assert {r["status"]: r["count"] for r in body["today_by_status"]} == {
        "new": 2,
        "paid": 1,
        "delivery_failed": 1,
    }
    assert body["low_stock_threshold"] == 5
    assert body["low_stock"] == []  # 10 en stock : au-dessus du seuil
    assert body["refusal_rates"] == [
        {
            "seller_id": str(seller.public_id),
            "full_name": seller.full_name,
            "orders_attempted": 2,
            "orders_refused": 1,
            "refusal_rate_percent": 50,
        }
    ]


def test_subscriptions_expiring_within_3_days_unless_already_extended(
    admin, make_seller, subscribe
):
    now = timezone.now()
    soon, extended, later = make_seller(), make_seller(), make_seller()
    subscribe(soon, 1, starts_at=now - timedelta(days=28), ends_at=now + timedelta(days=2))
    # Prolongation « à la suite » : l'ancienne période passe en « expirée », la nouvelle est active.
    subscribe(
        extended,
        2,
        starts_at=now - timedelta(days=28),
        ends_at=now + timedelta(days=2),
        status="expired",
    )
    subscribe(extended, 2, starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=32))
    subscribe(later, 1, starts_at=now - timedelta(days=20), ends_at=now + timedelta(days=10))

    body = admin.get("/api/v1/admin/indicators").json()

    assert [s["full_name"] for s in body["subscriptions_expiring"]] == [soon.full_name]
    assert body["subscriptions_expiring"][0]["level"] == 1


def test_seller_indicators_count_only_their_own_orders(
    make_order, seller, seller_client, make_seller, subscribe
):
    subscribe(
        seller, 1, starts_at=timezone.now(), ends_at=timezone.now() + timedelta(days=9, hours=1)
    )
    for outcome in ("delivered", "delivered", "refused"):
        _attempt(make_order(), outcome)
    make_order()  # pas encore de tentative
    other = make_seller()
    _attempt(make_order(seller=other), "refused")

    body = seller_client(seller).get("/api/v1/seller/indicators").json()

    assert body == {
        "orders_this_month": 4,
        "orders_attempted": 3,
        "orders_delivered": 2,
        "delivery_success_percent": 67,
        "last_30_days_attempted": 3,
        "last_30_days_delivered": 2,
        "last_30_days_success_percent": 67,
        "subscription_days_left": 10,
        "sales_this_month_xof": 0,
        "commission_this_month_xof": 0,
        "orders_trend_percent": None,
        "sales_trend_percent": None,
        "commission_trend_percent": None,
    }


def test_month_sales_estimated_profit_and_trend_vs_last_month(
    make_order, product, seller, seller_client
):
    from apps.orders.models import Order, OrderItem

    def order_with(quantity, *, kept=None, status=None, last_month=False):
        order = make_order()
        OrderItem.objects.create(
            order=order,
            product=product,
            quantity=quantity,
            quantity_kept=kept,
            unit_price_xof=15_000,
            unit_commission_xof=3_000,
        )
        if status:
            Order.objects.filter(pk=order.pk).update(status=status)
        if last_month:
            first = timezone.localtime().replace(day=1)
            Order.objects.filter(pk=order.pk).update(created_at=first - timedelta(days=3))

    order_with(2)  # 30 000 F de ventes, 6 000 F de commission
    order_with(3, kept=1)  # livrée en partie : seule la quantité gardée compte
    order_with(5, status="cancelled")  # annulée : ne compte pas
    order_with(2, last_month=True)  # mois dernier : 1 commande, 30 000 F

    body = seller_client(seller).get("/api/v1/seller/indicators").json()

    assert (body["sales_this_month_xof"], body["commission_this_month_xof"]) == (45_000, 9_000)
    assert body["orders_trend_percent"] == 100  # 2 commandes contre 1
    assert body["sales_trend_percent"] == 50  # 45 000 contre 30 000
    assert body["commission_trend_percent"] == 50


def test_sellers_cannot_read_admin_indicators(seller, seller_client):
    assert seller_client(seller).get("/api/v1/admin/indicators").status_code == 403


def test_the_30_day_rate_ignores_older_attempts(make_order, seller, seller_client):
    from apps.logistics.models import DeliveryAttempt

    _attempt(make_order(), "refused")
    _attempt(make_order(), "delivered")
    DeliveryAttempt.objects.filter(outcome="refused").update(
        created_at=timezone.now() - timedelta(days=40)
    )

    body = seller_client(seller).get("/api/v1/seller/indicators").json()

    assert (body["delivery_success_percent"], body["last_30_days_success_percent"]) == (50, 100)


def test_seller_mix_and_open_disputes_for_the_dashboard(admin, make_seller, subscribe, make_order):
    """Tableau de bord : répartition des vendeurs (essai, niveaux) et litiges ouverts."""
    from django.utils import timezone

    from apps.accounts.models import SellerProfile
    from apps.orders.models import Dispute

    def approved():
        s = make_seller()
        s.status = SellerProfile.Status.APPROVED
        s.reviewed_at = timezone.now()
        s.save()
        return s

    approved()  # sans abonnement (DEC-144 : plus d'essai gratuit)
    subscribe(approved(), 2)
    subscribe(approved(), 2)
    with_order = approved()
    order = make_order(seller=with_order)  # sans abonnement
    Dispute.objects.create(order=order, seller=with_order, reason="other", message="?")

    mix = admin.get("/api/v1/admin/indicators").json()["seller_mix"]
    dashboard = admin.get("/api/v1/admin/dashboard").json()

    assert {row["key"]: row["count"] for row in mix} == {"level_2": 2, "none": 2}
    assert dashboard["disputes_open"] == 1


# --- L1-B-07 (DEC-160) : vocabulaire « commission estimée », jamais « bénéfice » --------------


def test_L1_B_07_seller_indicators_help_text_says_commission_estimated_not_profit():
    from apps.orders.api.seller_indicators import SellerIndicatorsSerializer

    help_text = SellerIndicatorsSerializer().fields["commission_this_month_xof"].help_text

    assert "commission estimée" in help_text.lower()
    assert "bénéfice" not in help_text.lower() and "benefice" not in help_text.lower()


def test_p06_dashboard_query_count_does_not_grow_with_sellers_and_orders(
    admin, make_seller, subscribe, make_order, django_assert_max_num_queries
):
    """P-06 (relecture, 22/12) : 51 requêtes étaient mesurées sur l'accueil admin (14
    vendeurs). `awaiting_seller_overdue` ne doit plus recalculer tout `admin_indicators()`
    (taux de refus par vendeur, abonnements qui expirent...) pour un simple compte."""
    for _ in range(12):
        s = make_seller()
        subscribe(s, 1)

    with django_assert_max_num_queries(25):
        response = admin.get("/api/v1/admin/dashboard")

    assert response.status_code == 200
    assert "awaiting_seller_overdue" in response.json()
