"""Espace admin (A1 à A5) : devis de livraison, journal, retards d'espèces, accueil, réglages."""

from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.logistics.models import CashRemittance, ReceivingAccounts
from apps.orders.models import Order

ORDERS = "/api/v1/admin/orders"


def _kept(*lines):
    return [{"product_id": str(p.public_id), "quantity": q} for p, q in lines]


def _deliver(client, order, kept, amount=None):
    payload = {"outcome": "delivered", "kept": _kept(*kept)}
    if amount is not None:
        # DEC-134 : dans Dakar, le livreur encaisse aussi la livraison.
        payload["amount_collected_xof"] = amount + (
            order.transport_fee_xof if order.is_dakar else 0
        )
    return client.post(f"{ORDERS}/{order.public_id}/delivery", payload, format="json")


def _journal(client, order):
    return client.get(f"{ORDERS}/{order.public_id}/journal").json()


# --- Devis de livraison (A4, A5)


def test_quote_in_dakar_is_the_kept_products_plus_delivery(admin_client, shipped, watch, bag):
    order = shipped([(watch, 2), (bag, 1)])

    quote = admin_client.post(
        f"{ORDERS}/{order.public_id}/delivery-quote",
        {"kept": _kept((watch, 2), (bag, 0))},
        format="json",
    ).json()

    assert quote == {
        "products_xof": 2 * watch.price_xof,
        "transport_xof": 2_500,  # DEC-134 : zone 5 ; livraison due en entier (DEC-43)
        "to_collect_xof": 2 * watch.price_xof + 2_500,
        "commission_xof": 2 * watch.commission_xof,
        "nothing_kept": False,
    }
    # Le serveur accepte exactement ce montant à la saisie, et rien d'autre.
    assert (
        _deliver(admin_client, order, [(watch, 2), (bag, 0)], quote["products_xof"] + 1).status_code
        == 409
    )
    assert (
        _deliver(admin_client, order, [(watch, 2), (bag, 0)], quote["products_xof"]).status_code
        == 200
    )


def test_quote_outside_dakar_adds_the_full_transport_and_matches_the_payment(
    admin_client, shipped, watch, bag, thies
):
    order = shipped([(watch, 2), (bag, 1)], city=thies)
    quote = admin_client.post(
        f"{ORDERS}/{order.public_id}/delivery-quote",
        {"kept": _kept((watch, 1), (bag, 0))},
        format="json",
    ).json()

    assert quote["to_collect_xof"] == watch.price_xof + thies.transport_fee_xof
    assert quote["commission_xof"] == watch.commission_xof
    _deliver(admin_client, order, [(watch, 1), (bag, 0)])
    paid = admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-77", "amount_xof": quote["to_collect_xof"]},
        format="json",
    )
    assert paid.json()["status"] == "paid"


def test_quote_changes_nothing_and_flags_a_total_refusal(admin_client, shipped, watch):
    order = shipped([(watch, 1)])

    quote = admin_client.post(
        f"{ORDERS}/{order.public_id}/delivery-quote", {"kept": _kept((watch, 0))}, format="json"
    ).json()

    assert quote["nothing_kept"] is True and quote["to_collect_xof"] == 0
    order.refresh_from_db()
    assert order.status == Order.Status.SHIPPING
    assert order.items.get().quantity_kept is None


def test_quote_refuses_impossible_quantities(admin_client, shipped, watch):
    order = shipped([(watch, 1)])

    response = admin_client.post(
        f"{ORDERS}/{order.public_id}/delivery-quote", {"kept": _kept((watch, 2))}, format="json"
    )

    assert response.json()["error"]["code"] == "invalid_kept_quantity"


# --- Journal (DEC-97)


def test_journal_keeps_amounts_references_quantities_author_and_date(
    admin_client, admin_user, shipped, watch, bag, thies
):
    order = shipped([(watch, 2), (bag, 1)], city=thies)
    _deliver(admin_client, order, [(watch, 2), (bag, 0)])
    expected = 2 * watch.price_xof + thies.transport_fee_xof
    admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "orange_money", "provider_reference": "OM-123", "amount_xof": expected},
        format="json",
    )
    admin_client.post(f"{ORDERS}/{order.public_id}/refused-return")

    journal = {e["action"]: e for e in _journal(admin_client, order)}

    delivery = journal["order.delivery_recorded"]
    assert delivery["label"] == "Livraison saisie"
    assert delivery["after"]["kept"] == {"Montre": 2, "Sac": 0}
    payment = journal["order.mobile_payment_confirmed"]
    assert payment["after"]["amount_xof"] == expected
    assert payment["after"]["reference"] == "OM-123"
    assert journal["order.refused_returned"]["after"]["returned"] == {"Sac": 1}
    assert all(e["actor"] == admin_user.username and e["at"] for e in journal.values())


def test_journal_keeps_the_cash_amount(admin_client, shipped, watch):
    order = shipped([(watch, 1)])
    _deliver(admin_client, order, [(watch, 1)], watch.price_xof)
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")

    journal = {e["action"]: e for e in _journal(admin_client, order)}

    cash = watch.price_xof + order.transport_fee_xof
    assert journal["order.delivery_recorded"]["after"]["amount_collected_xof"] == cash
    assert journal["order.cash_remitted"]["label"] == "Espèces reçues"
    assert journal["order.cash_remitted"]["after"]["amount_xof"] == cash


def test_seller_journal_shows_decisions_with_reason_and_cni_views(
    admin_client, admin_user, make_seller
):
    seller = make_seller()
    seller.phone_verified_at = timezone.now()
    seller.payout_phone = "+221770000001"
    seller.id_document = "id-documents/x.png"
    seller.save()
    admin_client.post(
        f"/api/v1/admin/sellers/{seller.public_id}/reject", {"reason": "CNI floue"}, format="json"
    )

    journal = admin_client.get(f"/api/v1/admin/sellers/{seller.public_id}/journal").json()

    assert [(e["label"], e["after"].get("note"), e["actor"]) for e in journal] == [
        ("Demande refusée", "CNI floue", admin_user.username)
    ]


def test_a_seller_cannot_read_a_journal(seller, seller_client, shipped, watch):
    order = shipped([(watch, 1)])

    assert seller_client(seller).get(f"{ORDERS}/{order.public_id}/journal").status_code == 403


# --- Espèces en retard (DEC-47 : remise sous 24 h après l'encaissement)


def test_cash_is_overdue_24_hours_after_collection(admin_client, shipped, watch):
    order = shipped([(watch, 1)])
    _deliver(admin_client, order, [(watch, 1)], watch.price_xof)
    remittance = CashRemittance.objects.get(order=order)

    remittance.collected_at = timezone.now() - timedelta(hours=23, minutes=50)
    remittance.save()
    assert admin_client.get(f"{ORDERS}/{order.public_id}").json()["cash"]["overdue"] is False

    remittance.collected_at = timezone.now() - timedelta(hours=24, minutes=10)
    remittance.save()
    body = admin_client.get(f"{ORDERS}/{order.public_id}").json()
    assert body["cash"]["overdue"] is True
    assert body["cash"]["amount_xof"] == watch.price_xof + order.transport_fee_xof
    assert admin_client.get("/api/v1/admin/dashboard").json()["cash_overdue"] == 1

    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")
    assert admin_client.get(f"{ORDERS}/{order.public_id}").json()["cash"]["overdue"] is False


# --- Accueil admin (A1)


def test_dashboard_counts_each_work_queue(admin_client, shipped, watch, bag, thies, make_order):
    make_order()  # Nouvelle
    in_dakar = shipped([(watch, 1), (bag, 1)])
    _deliver(admin_client, in_dakar, [(watch, 1), (bag, 0)], watch.price_xof)  # espèces + retour
    outside = shipped([(watch, 1)], city=thies)
    _deliver(admin_client, outside, [(watch, 1)])  # paiement attendu
    shipped([(bag, 1)])  # en livraison

    counts = admin_client.get("/api/v1/admin/dashboard").json()

    assert counts["orders_to_confirm"] == 1
    assert counts["orders_shipping"] == 1
    assert counts["cash_to_confirm"] == 1
    assert counts["payments_pending"] == 1
    assert counts["refused_returns_pending"] == 1
    assert counts["commissions_due"] == 0  # espèces pas encore remises : aucune commission


def test_dashboard_is_for_admins_only(seller, seller_client):
    assert seller_client(seller).get("/api/v1/admin/dashboard").status_code == 403
    assert APIClient().get("/api/v1/admin/dashboard").status_code == 403


# --- Numéros de réception (DEC-96)

SETTINGS = "/api/v1/admin/settings/receiving-accounts"


def test_receiving_numbers_are_an_admin_setting_and_changes_are_logged(admin_client, admin_user):
    assert admin_client.get(SETTINGS).json()["wave_number"] == ""

    admin_client.put(
        SETTINGS, {"wave_number": "TEST 70 000 00 00", "orange_money_number": ""}, format="json"
    )

    assert ReceivingAccounts.current().wave_number == "TEST 70 000 00 00"
    event = AuditEvent.objects.get(action="settings.receiving_accounts.updated")
    assert (event.actor, event.after["wave"]) == (admin_user, "TEST 70 000 00 00")


def test_a_seller_cannot_read_or_change_the_receiving_numbers(seller, seller_client):
    client = seller_client(seller)

    assert client.get(SETTINGS).status_code == 403
    assert (
        client.put(
            SETTINGS, {"wave_number": "x", "orange_money_number": ""}, format="json"
        ).status_code
        == 403
    )


# --- Recherche admin (A2, A3)


def test_admin_finds_orders_by_customer_and_sellers_by_name(admin_client, make_order, make_seller):
    make_order(customer_name="Fatou Sall", customer_phone="+221761234567")
    make_order(customer_name="Moussa Ndiaye")
    make_seller(full_name="Aminata Ba")

    orders = admin_client.get(f"{ORDERS}?search=4567").json()["results"]
    sellers = admin_client.get("/api/v1/admin/sellers?search=aminata").json()["results"]

    assert [o["customer"]["name"] for o in orders] == ["Fatou Sall"]
    assert [s["full_name"] for s in sellers] == ["Aminata Ba"]


def test_next_steps_follow_the_server_rules(admin_client, make_order, shipped, watch):
    new = make_order()
    on_the_road = shipped([(watch, 1)])

    assert admin_client.get(f"{ORDERS}/{new.public_id}").json()["next_steps"] == [
        "cancelled",
        "confirmed",
    ]
    # En livraison : le résultat se saisit par la livraison, pas par une étape.
    assert admin_client.get(f"{ORDERS}/{on_the_road.public_id}").json()["next_steps"] == []


def test_journal_names_each_step(admin_client, make_order):
    order = make_order()
    admin_client.post(
        f"{ORDERS}/{order.public_id}/transitions", {"to_status": "confirmed"}, format="json"
    )

    labels = [e["label"] for e in _journal(admin_client, order)]

    assert labels == ["Étape : Confirmée"]
