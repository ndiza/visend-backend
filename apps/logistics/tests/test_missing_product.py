"""Produit manquant avant l'expédition (DEC-99) : stock et argent.

L'admin signale les exemplaires introuvables ; la commande attend le choix du vendeur
(envoyer le reste ou tout annuler). Aucun délai automatique : il n'est pas encore décidé.
"""

import pytest
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.commissions.models import Commission
from apps.inventory.models import StockMovement
from apps.orders.models import Order
from apps.orders.services import CustomerInfo, OrderLineRequest, create_order, transition

ORDERS = "/api/v1/admin/orders"


@pytest.fixture
def prepared(seller, admin_user, dakar):
    """Commande confirmée puis en préparation : le stock est réservé."""

    def _make(lines):
        order = create_order(
            seller=seller,
            lines=[OrderLineRequest(p.public_id, q) for p, q in lines],
            customer=CustomerInfo("Awa", "+221770000001", "Médina", "Mosquée"),
            delivery_city_id=dakar.id,
            client_confirmed=True,
        ).order
        for step in ("confirmed", "preparing"):
            transition(order, step, actor=admin_user)
        return order

    return _make


@pytest.fixture
def seller_api(seller):
    client = APIClient()
    client.force_login(seller.user)
    return client


def _missing(client, order, lines):
    body = {"missing": [{"product_id": str(p.public_id), "quantity": q} for p, q in lines]}
    return client.post(f"{ORDERS}/{order.public_id}/missing-items", body, format="json")


def _choose(client, order, choice):
    return client.post(
        f"/api/v1/seller/orders/{order.public_id}/missing-choice", {"choice": choice}, format="json"
    )


def _stock(product):
    product.refresh_from_db()
    return product.stock_available


def _ship_deliver_remit(admin_client, admin_user, order, kept, amount):
    order.carrier_kind = "visend_courier"
    order.save()
    transition(order, "shipping", actor=admin_user)
    payload = {
        "outcome": "delivered",
        "kept": [{"product_id": str(p.public_id), "quantity": q} for p, q in kept],
        "amount_collected_xof": amount + order.transport_fee_xof,  # DEC-134
    }
    delivered = admin_client.post(f"{ORDERS}/{order.public_id}/delivery", payload, format="json")
    assert delivered.status_code == 200, delivered.json()
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")


def test_marking_missing_puts_the_order_on_hold_and_logs_it(
    admin_client, admin_user, prepared, watch, seller_api
):
    order = prepared([(watch, 3)])
    assert _stock(watch) == 7

    body = _missing(admin_client, order, [(watch, 1)]).json()

    assert body["status"] == "awaiting_seller"
    assert body["can_mark_missing"] is False
    assert body["next_steps"] == []  # aucun bouton d'étape : le vendeur choisit
    assert _stock(watch) == 7  # les exemplaires introuvables ne réapparaissent pas
    event = AuditEvent.objects.get(action="order.items_missing")
    assert event.actor == admin_user and event.after["missing"] == {"Montre": 1}
    assert AuditEvent.objects.get(action="product.units_missing").after["quantity"] == 1
    # Le vendeur est prévenu : la commande demande son choix, et elle compte sur son accueil.
    seen = seller_api.get(f"/api/v1/seller/orders/{order.public_id}").json()
    assert seen["missing_choice_expected"] is True
    assert seen["items"][0]["quantity_missing"] == 1
    summary = seller_api.get("/api/v1/seller/orders/summary").json()
    assert {
        "status": "awaiting_seller",
        "label": "Produit manquant : choix du vendeur",
        "count": 1,
    } in summary


def test_send_the_rest_charges_and_pays_commission_only_on_what_is_delivered(
    admin_client, admin_user, prepared, watch, bag, seller_api
):
    order = prepared([(watch, 2), (bag, 1)])
    _missing(admin_client, order, [(watch, 1)])

    body = _choose(seller_api, order, "send_rest").json()

    assert body["status"] == "preparing"
    # Montant attendu : 1 montre + 1 sac (le manquant n'est pas facturé).
    assert body["totals"]["expected_commission_xof"] == 3_000 + 7_500
    wrong = admin_client.post(
        f"{ORDERS}/{order.public_id}/delivery-quote",
        {
            "kept": [
                {"product_id": str(watch.public_id), "quantity": 2},
                {"product_id": str(bag.public_id), "quantity": 1},
            ]
        },
        format="json",
    )
    assert wrong.status_code == 400  # impossible de livrer l'exemplaire manquant

    _ship_deliver_remit(admin_client, admin_user, order, [(watch, 1), (bag, 1)], 15_000 + 22_000)

    assert Commission.objects.get(order=order).amount_xof == 3_000 + 7_500
    assert _stock(watch) == 8 and _stock(bag) == 9  # 1 montre manquante, jamais revenue


def test_cancel_releases_only_the_units_that_exist(admin_client, prepared, watch, bag, seller_api):
    order = prepared([(watch, 3), (bag, 1)])
    _missing(admin_client, order, [(watch, 2)])

    body = _choose(seller_api, order, "cancel").json()

    assert body["status"] == "cancelled"
    assert _stock(watch) == 7 + 1  # seule la montre trouvée revient
    assert _stock(bag) == 10
    assert not Commission.objects.filter(order=order).exists()
    releases = StockMovement.objects.filter(order=order, reason="release")
    assert sorted(m.delta for m in releases) == [1, 1]
    assert AuditEvent.objects.get(action="order.seller_choice").after == {"choice": "cancel"}


def test_everything_missing_can_only_be_cancelled(admin_client, prepared, watch, seller_api):
    order = prepared([(watch, 2)])
    _missing(admin_client, order, [(watch, 2)])

    refused = _choose(seller_api, order, "send_rest")
    assert refused.json()["error"]["code"] == "nothing_left"

    _choose(seller_api, order, "cancel")
    assert _stock(watch) == 8  # rien n'est remis : les 2 exemplaires n'existaient pas
    assert not StockMovement.objects.filter(order=order, reason="release").exists()


def test_no_automatic_outcome_and_admin_cannot_decide_for_the_seller(admin_client, prepared, watch):
    order = prepared([(watch, 2)])
    _missing(admin_client, order, [(watch, 1)])

    for target in ("preparing", "shipping", "cancelled"):
        refused = admin_client.post(
            f"{ORDERS}/{order.public_id}/transitions", {"to_status": target}, format="json"
        )
        assert refused.json()["error"]["code"] == "seller_choice_pending"
    assert Order.objects.get(pk=order.pk).status == "awaiting_seller"


@pytest.mark.parametrize("quantity", [0, 3])
def test_invalid_missing_quantities_change_nothing(admin_client, prepared, watch, quantity):
    order = prepared([(watch, 2)])

    response = _missing(admin_client, order, [(watch, quantity)])

    assert response.status_code == 400
    order.refresh_from_db()
    assert order.status == "preparing" and order.items.get().quantity_missing == 0
    assert not AuditEvent.objects.filter(action="order.items_missing").exists()


def test_missing_after_shipping_is_refused(admin_client, admin_user, prepared, watch):
    order = prepared([(watch, 1)])
    order.carrier_kind = "visend_courier"
    order.save()
    transition(order, "shipping", actor=admin_user)

    assert _missing(admin_client, order, [(watch, 1)]).status_code == 409


def test_only_the_owner_seller_chooses_and_only_when_asked(
    admin_client, prepared, watch, make_ordering_seller
):
    order = prepared([(watch, 2)])
    other = APIClient()
    other.force_login(make_ordering_seller(level=1, phone="+221770000555").user)

    assert _choose(other, order, "cancel").status_code == 404  # commande d'un autre vendeur
    mine = APIClient()
    mine.force_login(order.seller.user)
    assert _choose(mine, order, "cancel").json()["error"]["code"] == "no_choice_expected"
    assert Order.objects.get(pk=order.pk).status == "preparing"
