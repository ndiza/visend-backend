"""Éléments partagés par les tests de livraison, d'encaissement et de l'espace admin."""

import pytest
from rest_framework.test import APIClient

from apps.catalog.models import Product
from apps.orders.services import CustomerInfo, OrderLineRequest, create_order, transition


@pytest.fixture
def seller(make_ordering_seller):
    s = make_ordering_seller(level=1)
    s.payout_wallet, s.payout_phone, s.payout_account_name = "wave", "+221770000001", "Vendeur"
    s.save()
    return s


@pytest.fixture
def admin_client(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def watch(db):
    return Product.objects.create(
        name="Montre",
        description="d",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=10,
        status="published",
    )


@pytest.fixture
def bag(db):
    return Product.objects.create(
        name="Sac",
        description="d",
        price_xof=22_000,
        commission_xof=7_500,
        stock_available=10,
        status="published",
    )


@pytest.fixture
def shipped(seller, admin_user, dakar):
    def _make(lines, city=dakar):
        order = create_order(
            seller=seller,
            lines=[OrderLineRequest(p.public_id, q) for p, q in lines],
            customer=CustomerInfo("Awa", "+221770000001", "Médina", "Mosquée"),
            delivery_city_id=city.id,
            client_confirmed=True,
        ).order
        order.carrier_kind = "visend_courier"
        order.save()
        for step in ("confirmed", "preparing", "shipping"):
            transition(order, step, actor=admin_user)
        return order

    return _make
