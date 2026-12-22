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


def test_p_quick_settled_has_a_french_label_and_is_in_the_money_category(
    admin, admin_user, make_order
):
    """B-5 (rapport admin) : « Livrée et payée » (DEC-183) doit avoir un libellé français et
    apparaître dans le filtre « Argent »."""
    order = make_order()
    record(admin_user, "order.quick_settled", order, after={"status": "paid"})

    rows = admin.get(URL).json()["results"]
    assert rows[0]["label"] == "Commande livrée et payée"

    money = [r["action"] for r in admin.get(f"{URL}?category=money").json()["results"]]
    assert "order.quick_settled" in money


def test_every_emitted_action_code_has_a_french_label(admin):
    """B-5 : aucun code brut (``staff.created``, ``appeal.submitted``…) ne doit s'afficher
    sans libellé français lisible."""
    from apps.audit.selectors import ACTION_LABELS

    codes = [
        "order.quick_settled",
        "staff.created",
        "staff.deactivated",
        "staff.reactivated",
        "appeal.submitted",
        "appeal.answered",
        "appeal.auto_lifted",
        "payout_account.set",
        "payout_account.changed",
        "payout_account.locked",
        "zone.updated",
        "subscription.level_changed",
        "subscription.paid_online",
        "product.media_moved",
    ]
    for code in codes:
        assert code in ACTION_LABELS, f"{code} n'a pas de libellé français"
        assert ACTION_LABELS[code] != code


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
