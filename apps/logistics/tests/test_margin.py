"""Chiffre d'affaires et marge du mois (DEC-105, DEC-106) : argent, tests obligatoires."""

import pytest
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.catalog.models import CatalogSettings

ORDERS = "/api/v1/admin/orders"


def _deliver(client, order, kept, amount=None):
    payload = {
        "outcome": "delivered",
        "kept": [{"product_id": str(p.public_id), "quantity": q} for p, q in kept],
    }
    if amount is not None:
        # DEC-134 : dans Dakar, le livreur encaisse aussi la livraison.
        payload["amount_collected_xof"] = amount + (
            order.transport_fee_xof if order.is_dakar else 0
        )
    assert (
        client.post(f"{ORDERS}/{order.public_id}/delivery", payload, format="json").status_code
        == 200
    )


def _month(client):
    return client.get("/api/v1/admin/indicators").json()["month"]


@pytest.fixture
def priced(watch, bag):
    watch.purchase_price_xof = 8_000  # vente 15 000, commission 3 000
    watch.save()
    bag.purchase_price_xof = 10_000  # vente 22 000, commission 7 500
    bag.save()
    return watch, bag


def test_dakar_sales_and_margin_count_only_kept_and_paid_products(admin_client, shipped, priced):
    watch, bag = priced
    order = shipped([(watch, 2), (bag, 1)])
    _deliver(admin_client, order, [(watch, 2), (bag, 0)], amount=30_000)
    assert _month(admin_client)["sales_xof"] == 0  # livrée mais espèces pas encore remises

    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")

    assert _month(admin_client) == {
        "sales_xof": 30_000,
        "subscriptions_xof": 0,
        "transport_xof": 2_500,  # DEC-134 : livraison payée par le client dans Dakar
        "margin_xof": (15_000 - 8_000 - 3_000) * 2,  # le sac refusé ne compte pas
        "return_costs_xof": 0,
        "deductions_recovered_xof": 0,
        "missing_purchase_price": [],
    }


def test_outside_dakar_transport_is_shown_apart_and_not_in_margin(
    admin_client, shipped, priced, thies
):
    watch, _ = priced
    order = shipped([(watch, 1)], city=thies)
    _deliver(admin_client, order, [(watch, 1)])
    admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-M1", "amount_xof": 17_500},
        format="json",
    )

    month = _month(admin_client)

    assert (month["sales_xof"], month["transport_xof"], month["margin_xof"]) == (
        15_000,
        2_500,
        4_000,
    )


def test_a_missing_purchase_price_shows_no_margin_at_all(admin_client, shipped, priced):
    watch, bag = priced
    bag.purchase_price_xof = None
    bag.save()
    order = shipped([(watch, 1), (bag, 1)])
    _deliver(admin_client, order, [(watch, 1), (bag, 1)], amount=37_000)
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")

    month = _month(admin_client)

    assert month["margin_xof"] is None  # jamais une marge partielle présentée comme exacte
    assert month["missing_purchase_price"] == ["Sac"]
    assert month["sales_xof"] == 37_000


def test_the_purchase_price_is_frozen_when_the_order_is_placed(admin_client, shipped, priced):
    watch, _ = priced
    order = shipped([(watch, 1)])
    watch.purchase_price_xof = 12_000  # changé après la commande
    watch.save()
    _deliver(admin_client, order, [(watch, 1)], amount=15_000)
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")

    assert _month(admin_client)["margin_xof"] == 15_000 - 8_000 - 3_000


def test_subscriptions_are_a_separate_amount(admin_client, seller):
    # DEC-168 : le vendeur de ce dossier est déjà abonné au niveau 1 (`make_ordering_seller`),
    # une période en cours — un renouvellement au même niveau doit donc s'enchaîner (« à la
    # suite », relecture du 12/12 bloquant 5 : « Aujourd'hui » ferait perdre les jours
    # restants) ; le prix reste plein, sans prorata.
    admin_client.post(
        f"/api/v1/admin/sellers/{seller.public_id}/subscriptions",
        {
            "level": 1,
            "months": 2,
            "start": "after_current",
            "method": "wave",
            "reference": "ABO-M1",
        },
        format="json",
    )

    month = _month(admin_client)

    assert month["subscriptions_xof"] == 2 * 9_900
    assert month["sales_xof"] == 0


def test_sellers_never_see_the_purchase_price(admin_client, shipped, priced, seller):
    watch, _ = priced
    order = shipped([(watch, 1)])
    client = APIClient()
    client.force_login(seller.user)

    responses = [
        client.get("/api/v1/seller/products"),
        client.get(f"/api/v1/seller/products/{watch.public_id}"),
        client.get(f"/api/v1/seller/orders/{order.public_id}"),
        client.get("/api/v1/seller/orders"),
    ]

    for response in responses:
        assert response.status_code == 200
        assert "purchase" not in response.content.decode()
    admin = admin_client.get(f"/api/v1/admin/products/{watch.public_id}").json()
    assert admin["purchase_price_xof"] == 8_000


def test_low_stock_threshold_is_an_admin_setting(admin_client, admin_user, watch, bag, seller):
    assert CatalogSettings.current().low_stock_threshold == 5
    # watch : 10 en stock, bag : 10 en stock (fixtures), moins ce que d'autres tests réservent
    assert _names(admin_client) == []

    admin_client.put("/api/v1/admin/settings/catalog", {"low_stock_threshold": 10}, format="json")

    assert sorted(_names(admin_client)) == ["Montre", "Sac"]
    event = AuditEvent.objects.get(action="settings.catalog.updated")
    assert (event.actor, event.before, event.after) == (
        admin_user,
        {"low_stock_threshold": 5},
        {"low_stock_threshold": 10},
    )
    client = APIClient()
    client.force_login(seller.user)
    assert client.get("/api/v1/admin/settings/catalog").status_code == 403


def _names(client):
    return [p["name"] for p in client.get("/api/v1/admin/indicators").json()["low_stock"]]


def test_dec173_return_costs_are_shown_but_never_recovered_on_commissions(
    admin_client, shipped, priced, thies, seller
):
    from datetime import timedelta

    from django.utils import timezone

    from apps.accounts.models import SellerProfile

    watch, _ = priced
    # Vendeur inscrit il y a plus de 3 mois : depuis DEC-173, aucune retenue n'est faite
    # au vendeur, que ce soit pendant les 3 premiers mois ou après.
    SellerProfile.objects.filter(pk=seller.pk).update(
        created_at=timezone.now() - timedelta(days=120)
    )
    refused = shipped([(watch, 1)], city=thies)
    admin_client.post(
        f"{ORDERS}/{refused.public_id}/delivery", {"outcome": "refused"}, format="json"
    )
    month = _month(admin_client)
    # Le coût du transport aller-retour est visible comme coût d'Access Digital Groupe.
    assert (month["return_costs_xof"], month["deductions_recovered_xof"]) == (5_000, 0)

    paid = shipped([(watch, 1)], city=thies)
    _deliver(admin_client, paid, [(watch, 1)])
    admin_client.post(
        f"{ORDERS}/{paid.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-R1", "amount_xof": 17_500},
        format="json",
    )

    month = _month(admin_client)
    # Pas de retenue : la commission suivante est entière, rien à récupérer.
    assert (month["return_costs_xof"], month["deductions_recovered_xof"]) == (5_000, 0)
    assert month["margin_xof"] == 15_000 - 8_000 - 3_000  # la marge ne change pas (DEC-106)
