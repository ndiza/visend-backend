"""Fixtures pytest partagées par les applications métier."""

import pytest
from django.contrib.auth import get_user_model

from apps.accounts.models import SellerProfile
from apps.catalog.models import Product
from apps.logistics.models import DeliveryCity
from apps.orders.models import Order


@pytest.fixture
def admin_user(db):
    return get_user_model().objects.create_user(
        username="admin", password="Mot-de-passe-admin-1", role="admin"
    )


@pytest.fixture
def make_seller(db):
    counter = {"n": 0}

    def _make(**overrides):
        counter["n"] += 1
        n = counter["n"]
        user = get_user_model().objects.create_user(username=f"vendeur{n}", password="Mdp-test-123")
        values = {
            "user": user,
            "full_name": f"Vendeur {n}",
            "legal_status": SellerProfile.LegalStatus.INDIVIDUAL,
            "phone": f"+22177000{n:04d}",
        }
        values.update(overrides)
        return SellerProfile.objects.create(**values)

    return _make


@pytest.fixture
def seller(make_seller):
    return make_seller()


@pytest.fixture
def product(db):
    return Product.objects.create(
        name="Montre",
        description="Montre connectée",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=10,
        status=Product.Status.PUBLISHED,
    )


@pytest.fixture
def dakar(db):
    return DeliveryCity.objects.create(name="Dakar", is_dakar=True, transport_fee_xof=0)


@pytest.fixture
def thies(db):
    return DeliveryCity.objects.create(name="Thiès", is_dakar=False, transport_fee_xof=2_500)


@pytest.fixture
def make_order(seller, dakar):
    def _make(**overrides):
        values = {
            "seller": seller,
            "plan_level_at_creation": 1,
            "customer_name": "Awa Diop",
            "customer_phone": "+221770000001",
            "customer_address": "Médina, rue 11",
            "customer_landmark": "Près de la mosquée",
            "delivery_city": dakar,
            "is_dakar": True,
            "transport_fee_xof": 0,
        }
        values.update(overrides)
        return Order.objects.create(**values)

    return _make
