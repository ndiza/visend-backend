"""Fixtures pytest partagées par les applications métier."""

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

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
            # DEC-175 : adresse déjà confirmée par défaut, pour ne pas bloquer les tests qui ne
            # portent pas sur cette règle. Passez `email_verified_at=None` pour la tester.
            "email_verified_at": timezone.now(),
        }
        values.update(overrides)
        return SellerProfile.objects.create(**values)

    return _make


@pytest.fixture
def seller(make_seller):
    return make_seller()


@pytest.fixture
def subscribe(db):
    """Abonne un vendeur à un niveau, payé, sur une période donnée (par défaut : en cours)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.subscriptions.models import Subscription, SubscriptionPlan

    def _subscribe(seller, level, *, starts_at=None, ends_at=None, status="active"):
        now = timezone.now()
        plan = SubscriptionPlan.objects.get(level=level)
        return Subscription.objects.create(
            seller=seller,
            plan=plan,
            price_xof=plan.price_xof,
            starts_at=starts_at or now - timedelta(days=1),
            ends_at=ends_at or now + timedelta(days=29),
            status=status,
        )

    return _subscribe


@pytest.fixture
def make_ordering_seller(make_seller, subscribe, admin_user):
    """Vendeur validé par l'admin (DEC-75) et abonné au niveau demandé : il peut commander."""
    from django.utils import timezone

    def _make(level=2, **overrides):
        seller = make_seller(**overrides)
        seller.status = SellerProfile.Status.APPROVED
        seller.reviewed_by = admin_user
        seller.reviewed_at = timezone.now()
        seller.save()
        subscribe(seller, level)
        return seller

    return _make


@pytest.fixture
def seller_client(db):
    """Client API connecté avec la session d'un vendeur."""
    from rest_framework.test import APIClient

    def _client(seller_profile):
        client = APIClient()
        client.force_login(seller_profile.user)
        return client

    return _client


@pytest.fixture
def product(db):
    return Product.objects.create(
        name="Montre",
        description="Montre connectée",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=10,
        status=Product.Status.PUBLISHED,
        visible_in_trial=True,
    )


@pytest.fixture
def dakar(db):
    return DeliveryCity.objects.create(name="Dakar", zone_id=5)  # DEC-134 : 2 500 F


@pytest.fixture
def thies(db):
    return DeliveryCity.objects.create(name="Thiès", zone_id=0)  # DEC-135 : 2 500 F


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
