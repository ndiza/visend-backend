"""Produits et client vendeur partagés par les tests de commandes."""

import pytest

from apps.catalog.models import Product


@pytest.fixture
def watch(db):
    return Product.objects.create(
        name="Montre",
        description="d",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=5,
        status="published",
    )


@pytest.fixture
def bag(db):
    return Product.objects.create(
        name="Sac",
        description="d",
        price_xof=22_000,
        commission_xof=7_500,
        stock_available=2,
        status="published",
    )


@pytest.fixture
def client(make_ordering_seller, seller_client):
    seller = make_ordering_seller(level=2)
    c = seller_client(seller)
    c.seller = seller
    return c
