"""Journal global (SC-41) : toutes les actions, filtrées, avec l'objet en clair."""

import pytest
from rest_framework.test import APIClient

from apps.audit.services import record

URL = "/api/v1/admin/journal"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def test_lists_every_action_newest_first_with_a_readable_object(
    admin, admin_user, make_order, product, thies
):
    order = make_order(customer_name="Fatou Sall")
    record(admin_user, "order.cash_remitted", order, after={"amount_xof": 25_000})
    record(
        admin_user,
        "product.stock_adjusted",
        product,
        after={"delta": 5, "stock": 15, "note": "Arrivage"},
    )
    record(
        admin_user,
        "city.updated",
        thies,
        before={"transport_fee_xof": 2_500},
        after={"transport_fee_xof": 3_000},
    )

    rows = admin.get(URL).json()["results"]

    assert [r["object"] for r in rows] == [
        "Ville Thiès",
        f"Produit {product.name}",
        "Commande de Fatou Sall",
    ]
    assert rows[2]["link"] == f"/admin/commandes/{order.public_id}"
    assert rows[2]["label"] == "Espèces reçues" and rows[2]["after"]["amount_xof"] == 25_000
    assert all(r["actor"] == admin_user.username for r in rows)


def test_filters_by_category(admin, admin_user, make_order, product):
    order = make_order()
    record(admin_user, "order.mobile_payment_confirmed", order, after={"amount_xof": 1})
    record(admin_user, "order.transition", order, after={"status": "confirmed"})
    record(admin_user, "product.stock_adjusted", product, after={"delta": 1})

    money = [r["action"] for r in admin.get(f"{URL}?category=money").json()["results"]]
    stock = [r["action"] for r in admin.get(f"{URL}?category=stock").json()["results"]]

    assert money == ["order.mobile_payment_confirmed"]
    assert stock == ["product.stock_adjusted"]


def test_sellers_cannot_read_the_global_journal(seller, seller_client):
    assert seller_client(seller).get(URL).status_code == 403
