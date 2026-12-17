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


@pytest.mark.parametrize("url", SELLER_ROUTES)
def test_dec175_a_session_opened_before_confirming_the_email_is_cut_off(seller, seller_client, url):
    """Un onglet resté ouvert avant la confirmation de l'adresse ne doit pas continuer à
    utiliser l'espace vendeur (la connexion elle-même est déjà refusée, LoginView)."""
    seller.email_verified_at = None
    seller.save(update_fields=["email_verified_at"])
    client = seller_client(seller)

    response = client.get(url)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "email_not_verified"
    assert response.json()["error"]["message"] == "Confirmez d'abord votre adresse e-mail."


def test_dec175_auth_me_and_logout_still_work_for_an_unconfirmed_session(seller, seller_client):
    """Le frontend doit pouvoir lire l'état et se déconnecter proprement (ni l'un ni l'autre
    ne passe par `IsSeller`)."""
    seller.email_verified_at = None
    seller.save(update_fields=["email_verified_at"])
    client = seller_client(seller)

    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/logout").status_code == 204


def test_seller_views_never_query_products_directly():
    """backend-architecture §4 : toute lecture vendeur passe par catalog.selectors."""
    root = Path(__file__).resolve().parent.parent / "apps"
    offenders = [
        str(path.relative_to(root))
        for path in root.glob("*/api/*.py")
        if not path.name.startswith("admin_")  # vues admin : voir le test suivant
        and "Product.objects" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


def test_every_admin_view_is_restricted_to_the_admin_role():
    """Les fichiers admin_*.py voient tout : chaque vue exige le rôle admin, ou l'équipe
    (admin ou employé, DEC-156) pour les tâches du quotidien. Jamais un vendeur."""
    import re

    root = Path(__file__).resolve().parent.parent / "apps"
    for path in root.glob("*/api/admin_*.py"):
        source = path.read_text(encoding="utf-8")
        views = re.findall(r"^class (\w+)\((?:[^)]*View[^)]*)\):", source, re.M)
        guarded = re.findall(r"permission_classes = \[(?:IsAdminRole|IsTeam)\]", source)
        assert views, path.name
        assert len(guarded) == len(views), f"{path.name} : une vue sans IsAdminRole ni IsTeam"


ADMIN_ROUTES = [
    "/api/v1/admin/sellers",
    "/api/v1/admin/orders",
    "/api/v1/admin/products",
    "/api/v1/admin/commissions",
    "/api/v1/admin/payouts",
    "/api/v1/admin/dashboard",
    "/api/v1/admin/settings/receiving-accounts",
    "/api/v1/admin/cities",
    "/api/v1/admin/plans",
    "/api/v1/admin/journal",
    "/api/v1/admin/indicators",
    "/api/v1/admin/settings/catalog",
    "/api/v1/admin/subscriptions",
]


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
