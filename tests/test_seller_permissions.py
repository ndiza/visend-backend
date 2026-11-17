"""Accès aux routes vendeur : escalade de privilèges et architecture (testing-strategy §4)."""

from pathlib import Path

import pytest
from rest_framework.test import APIClient

SELLER_ROUTES = [
    "/api/v1/seller/products",
    "/api/v1/seller/access",
    "/api/v1/seller/orders",
    "/api/v1/seller/orders/summary",
    "/api/v1/seller/delivery-cities",
]


@pytest.mark.django_db
@pytest.mark.parametrize("url", SELLER_ROUTES)
def test_anonymous_visitors_are_refused(url):
    assert APIClient().get(url).status_code == 403


@pytest.mark.parametrize("url", SELLER_ROUTES)
def test_an_admin_is_not_a_seller(admin_user, url):
    client = APIClient()
    client.force_login(admin_user)

    assert client.get(url).status_code == 403


@pytest.mark.parametrize("url", SELLER_ROUTES)
def test_a_user_without_seller_profile_is_refused(django_user_model, url):
    user = django_user_model.objects.create_user(username="orphelin", password="Mdp-test-123")
    client = APIClient()
    client.force_login(user)

    assert client.get(url).status_code == 403


def test_seller_views_never_query_products_directly():
    """backend-architecture §4 : toute lecture vendeur passe par catalog.selectors."""
    root = Path(__file__).resolve().parent.parent / "apps"
    offenders = [
        str(path.relative_to(root))
        for path in root.glob("*/api/*.py")
        if "Product.objects" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


ADMIN_ROUTES = ["/api/v1/admin/sellers", "/api/v1/admin/orders"]


@pytest.mark.django_db
@pytest.mark.parametrize("url", ADMIN_ROUTES)
def test_anonymous_visitors_are_refused_on_admin_routes(url):
    assert APIClient().get(url).status_code == 403


@pytest.mark.parametrize("url", ADMIN_ROUTES)
def test_escalation_a_seller_on_admin_routes_gets_403(make_seller, url):
    """Suite obligatoire « escalade de privilèges » : vendeur sur /admin/* → 403."""
    client = APIClient()
    client.force_login(make_seller().user)

    assert client.get(url).status_code == 403
