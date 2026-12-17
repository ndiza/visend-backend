"""Circuit de l'argent : livraison, encaissement, commission, retenue, versement (A4b)."""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.models import AuditEvent
from apps.commissions.models import Commission, Payout, SellerCharge
from apps.core.working_time import add_hours, add_months
from apps.inventory.models import StockMovement
from apps.orders.models import Order

ORDERS = "/api/v1/admin/orders"


# --- Délais (DEC-174 : 7 jours sur 7, 24 h sur 24, sans jours fériés)


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (datetime(2026, 11, 16, 9, tzinfo=UTC), datetime(2026, 11, 17, 9, tzinfo=UTC)),  # lun → mar
        (
            datetime(2026, 11, 20, 15, tzinfo=UTC),
            datetime(2026, 11, 21, 15, tzinfo=UTC),
        ),  # ven → sam
        (
            # samedi 10 h → dimanche 10 h : le week-end compte (DEC-174).
            datetime(2026, 11, 21, 10, tzinfo=UTC),
            datetime(2026, 11, 22, 10, tzinfo=UTC),
        ),
    ],
)
def test_dec174_24_hours_count_every_day_of_the_week(start, expected):
    assert add_hours(start, 24) == expected


def test_add_months_keeps_the_last_day_of_short_months():
    assert add_months(datetime(2026, 11, 30, tzinfo=UTC), 3) == datetime(2027, 2, 28, tzinfo=UTC)


# --- Mise en place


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
    return client.post(f"{ORDERS}/{order.public_id}/delivery", payload, format="json")


def _stock(product):
    product.refresh_from_db()
    return product.stock_available


# --- Dakar : espèces


def test_dakar_full_flow_from_delivery_to_commission_paid(admin_client, shipped, watch, seller):
    order = shipped([(watch, 2)])

    body = _deliver(admin_client, order, [(watch, 2)], amount=30_000).json()
    assert body["status_label"] == "Livrée, en attente de remise"

    body = admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance").json()
    assert body["status"] == "paid"
    commission = Commission.objects.get(order=order)
    assert (commission.amount_xof, commission.status) == (6_000, "due")

    payout = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json"
    ).json()
    assert (payout["amount_xof"], payout["status"], payout["payout_phone"]) == (
        6_000,
        "pending",
        "+221770000001",
    )
    done = admin_client.post(
        f"/api/v1/admin/payouts/{payout['id']}/succeeded",
        {"provider_reference": "WV-123"},
        format="json",
    ).json()
    assert done["status"] == "succeeded"
    order.refresh_from_db()
    assert order.status == Order.Status.COMMISSION_PAID


def test_dec134_the_cash_must_match_the_kept_products_and_delivery(admin_client, shipped, watch):
    order = shipped([(watch, 2)])

    response = _deliver(admin_client, order, [(watch, 2)], amount=29_000)

    assert response.status_code == 409
    assert response.json()["error"]["details"] == {"expected_xof": 32_500, "received_xof": 31_500}
    order.refresh_from_db()
    assert order.status == Order.Status.SHIPPING  # rien n'a été enregistré


def test_dec174_the_commission_is_due_24_hours_after_remittance(admin_client, shipped, watch):
    order = shipped([(watch, 1)])
    _deliver(admin_client, order, [(watch, 1)], amount=15_000)
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")

    commission = Commission.objects.get(order=order)
    remitted_at = order.cash_remittance.remitted_at
    # Comparaison directe à une durée calendaire (DEC-174), sans dépendre de `add_hours`.
    assert commission.due_at == remitted_at + timedelta(hours=24)


def test_dec43_partial_delivery_commission_only_on_kept_products(admin_client, shipped, watch, bag):
    order = shipped([(watch, 2), (bag, 1)])
    assert (_stock(watch), _stock(bag)) == (8, 9)

    body = _deliver(admin_client, order, [(watch, 2), (bag, 0)], amount=30_000).json()

    assert body["is_partially_delivered"] is True
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")
    assert Commission.objects.get(order=order).amount_xof == 6_000  # pas de commission sur le sac


def test_dec43_dec45_after_delivery_the_seller_sees_the_kept_amounts(
    admin_client, shipped, watch, bag, seller, seller_client
):
    order = shipped([(watch, 2), (bag, 1)])
    _deliver(admin_client, order, [(watch, 2), (bag, 0)], amount=30_000)

    totals = seller_client(seller).get(f"/api/v1/seller/orders/{order.public_id}").json()["totals"]

    # Le sac refusé ne compte plus : ni dans le montant encaissé, ni dans la commission.
    assert totals["products_xof"] == 30_000
    assert totals["to_announce_xof"] == 32_500  # DEC-134 : livraison en plus, due en entier
    assert totals["expected_commission_xof"] == 6_000
    assert totals["counts_kept_only"] is True


# --- Produits refusés lors d'une livraison partielle (DEC-91)


def _refused_return(client, order):
    return client.post(f"{ORDERS}/{order.public_id}/refused-return")


def test_dec91_refused_products_stay_out_of_stock_until_back_at_the_depot(
    admin_client, shipped, watch, bag
):
    order = shipped([(watch, 2), (bag, 1)])
    body = _deliver(admin_client, order, [(watch, 2), (bag, 0)], amount=30_000).json()

    # Le sac est encore chez le livreur : un autre vendeur ne doit pas pouvoir le commander.
    assert (_stock(watch), _stock(bag)) == (8, 9)
    assert body["refused_return_pending"] is True
    pending = admin_client.get(f"{ORDERS}?refused_return_pending=true").json()["results"]
    assert [o["id"] for o in pending] == [str(order.public_id)]

    response = _refused_return(admin_client, order)

    assert response.status_code == 200
    assert response.json()["refused_return_pending"] is False
    assert response.json()["refused_returned_at"] is not None
    assert (_stock(watch), _stock(bag)) == (8, 10)  # seul le sac refusé revient
    movement = StockMovement.objects.get(order=order, reason=StockMovement.Reason.RETURN)
    assert (movement.product_id, movement.delta) == (bag.pk, 1)
    assert AuditEvent.objects.filter(action="order.refused_returned").count() == 1
    assert admin_client.get(f"{ORDERS}?refused_return_pending=true").json()["results"] == []


def test_dec91_the_return_cannot_be_recorded_twice(admin_client, shipped, watch, bag):
    order = shipped([(watch, 1), (bag, 1)])
    _deliver(admin_client, order, [(watch, 1), (bag, 0)], amount=15_000)
    _refused_return(admin_client, order)

    again = _refused_return(admin_client, order)

    assert again.json()["error"]["code"] == "refused_already_returned"
    assert _stock(bag) == 10  # pas de double remise en stock


def test_dec91_needs_refused_products(admin_client, shipped, watch):
    full = shipped([(watch, 1)])
    _deliver(admin_client, full, [(watch, 1)], amount=15_000)
    not_delivered = shipped([(watch, 1)])

    for order in (full, not_delivered):
        response = _refused_return(admin_client, order)
        assert response.json()["error"]["code"] == "no_refused_items"
    assert _stock(watch) == 8


def test_dec91_a_seller_cannot_confirm_the_return(
    seller_client, seller, admin_client, shipped, watch, bag
):
    order = shipped([(watch, 1), (bag, 1)])
    _deliver(admin_client, order, [(watch, 1), (bag, 0)], amount=15_000)

    # Même le vendeur de la commande : l'action est réservée à l'admin.
    assert _refused_return(seller_client(seller), order).status_code == 403
    assert _stock(bag) == 9


def test_every_product_needs_a_kept_quantity(admin_client, shipped, watch, bag):
    order = shipped([(watch, 1), (bag, 1)])

    response = _deliver(admin_client, order, [(watch, 1)], amount=15_000)

    assert response.json()["error"]["code"] == "kept_items_required"


# --- Hors de Dakar : paiement mobile


def test_dec51_outside_dakar_the_payment_includes_the_full_transport(
    admin_client, shipped, watch, bag, thies
):
    order = shipped([(watch, 1), (bag, 1)], city=thies)
    _deliver(admin_client, order, [(watch, 1), (bag, 0)])

    wrong = admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-1", "amount_xof": 15_000},
        format="json",
    )
    assert wrong.json()["error"]["details"]["expected_xof"] == 17_500

    body = admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-1", "amount_xof": 17_500},
        format="json",
    ).json()
    assert body["status"] == "paid"
    assert Commission.objects.get(order=order).amount_xof == 3_000


# --- Refus total : Access Digital Groupe paie tous les retours (DEC-173)


def _refuse(client, order):
    return client.post(
        f"{ORDERS}/{order.public_id}/delivery", {"outcome": "refused"}, format="json"
    )


def _age_seller(seller, days):
    SellerProfile.objects.filter(pk=seller.pk).update(
        created_at=timezone.now() - timedelta(days=days)
    )
    seller.refresh_from_db()


def test_dec173_refusal_outside_dakar_after_3_months_has_no_charge(
    admin_client, shipped, watch, seller, thies, seller_client
):
    _age_seller(seller, 120)
    refused = shipped([(watch, 1)], city=thies)
    assert _refuse(admin_client, refused).json()["status"] == "delivery_failed"
    assert not SellerCharge.objects.exists()  # transport aller-retour à la charge d'ADG

    # Prochaine commande payée : commission entière, sans retenue.
    order = shipped([(watch, 1)], city=thies)
    _deliver(admin_client, order, [(watch, 1)])
    admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-2", "amount_xof": 17_500},
        format="json",
    )
    commission = Commission.objects.get(order=order)
    assert (commission.deducted_xof, commission.net_xof, commission.status) == (0, 3_000, "due")

    summary = seller_client(seller).get("/api/v1/seller/commissions/summary").json()
    assert summary["outstanding_charges_xof"] == 0


def test_dec173_no_charge_during_the_first_3_months(admin_client, shipped, watch, seller, thies):
    _age_seller(seller, 30)

    _refuse(admin_client, shipped([(watch, 1)], city=thies))

    assert not SellerCharge.objects.exists()


def test_dec173_no_charge_in_dakar(admin_client, shipped, watch, seller):
    _age_seller(seller, 120)

    _refuse(admin_client, shipped([(watch, 1)]))

    assert not SellerCharge.objects.exists()


def test_dec173_refusal_then_new_attempt_then_delivered_gives_full_commission(
    admin_client, shipped, watch, seller, thies
):
    """Refus total hors de Dakar, une relance repart sans jamais repasser par le dépôt, puis
    le colis est finalement livré : commission normale, sans aucune retenue."""
    _age_seller(seller, 120)
    order = shipped([(watch, 1)], city=thies)

    assert _refuse(admin_client, order).json()["status"] == "delivery_failed"
    assert not SellerCharge.objects.exists()

    admin_client.post(
        f"{ORDERS}/{order.public_id}/transitions",
        {"to_status": "shipping", "carrier_kind": "visend_courier"},
        format="json",
    )
    _deliver(admin_client, order, [(watch, 1)])
    admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-3", "amount_xof": 17_500},
        format="json",
    )

    commission = Commission.objects.get(order=order)
    assert (commission.deducted_xof, commission.net_xof, commission.status) == (0, 3_000, "due")
    assert not SellerCharge.objects.exists()


def test_dec173_refusal_then_back_to_the_depot_has_no_charge(
    admin_client, shipped, watch, seller, thies
):
    """Refus total hors de Dakar, le colis revient au dépôt (échec de livraison, DEC-69) :
    toujours aucune retenue sur le vendeur."""
    _age_seller(seller, 120)
    order = shipped([(watch, 1)], city=thies)

    _refuse(admin_client, order)
    admin_client.post(
        f"{ORDERS}/{order.public_id}/transitions", {"to_status": "returned"}, format="json"
    )

    assert not SellerCharge.objects.exists()
    assert _stock(watch) == 10


def test_dec69_failed_then_returned_releases_the_stock(admin_client, shipped, watch):
    order = shipped([(watch, 2)])
    _refuse(admin_client, order)
    assert _stock(watch) == 8

    admin_client.post(
        f"{ORDERS}/{order.public_id}/transitions", {"to_status": "returned"}, format="json"
    )

    assert _stock(watch) == 10


# --- Versements (DEC-62, DEC-80)


@pytest.fixture
def due_commissions(admin_client, shipped, watch):
    def _make(n):
        result = []
        for _ in range(n):
            order = shipped([(watch, 1)])
            _deliver(admin_client, order, [(watch, 1)], amount=15_000)
            admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")
            result.append(Commission.objects.get(order=order))
        return result

    return _make


def test_dec62_one_payout_for_a_batch(admin_client, due_commissions):
    commissions = due_commissions(3)

    body = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [c.id for c in commissions]}, format="json"
    ).json()

    assert body["amount_xof"] == 9_000
    assert Commission.objects.filter(status="approved").count() == 3


def test_dec80_commissions_of_a_suspended_seller_are_frozen(
    admin_client, due_commissions, seller, admin_user
):
    commission = due_commissions(1)[0]
    seller.status, seller.reviewed_by, seller.reviewed_at = "suspended", admin_user, timezone.now()
    seller.save()

    response = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json"
    )

    assert response.json()["error"]["code"] == "seller_suspended"
    assert not Payout.objects.exists()


def test_a_failed_payout_puts_the_commissions_back(admin_client, due_commissions):
    commission = due_commissions(1)[0]
    payout = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json"
    ).json()

    admin_client.post(f"/api/v1/admin/payouts/{payout['id']}/failed")

    commission.refresh_from_db()
    assert (commission.status, commission.payout_id) == ("due", None)


def test_a_commission_cannot_be_paid_twice(admin_client, due_commissions):
    commission = due_commissions(1)[0]
    admin_client.post("/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json")

    again = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json"
    )

    assert again.json()["error"]["code"] == "not_due"
    assert Payout.objects.count() == 1


def test_the_seller_sees_only_its_commissions(due_commissions, seller, seller_client, make_seller):
    due_commissions(2)

    mine = seller_client(seller).get("/api/v1/seller/commissions").json()
    other = seller_client(make_seller()).get("/api/v1/seller/commissions").json()

    assert (mine["count"], other["count"]) == (2, 0)


def test_a_seller_cannot_trigger_payouts(due_commissions, seller, seller_client):
    commission = due_commissions(1)[0]

    response = seller_client(seller).post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json"
    )

    assert response.status_code == 403


# --- Vérifications demandées par le fondateur (17/11/2026)


def test_outside_dakar_partial_delivery_kept_products_plus_full_transport(
    admin_client, shipped, watch, bag, thies, seller, seller_client
):
    """Thiès, refus partiel : le client paie les produits gardés + tout le transport (DEC-43,
    DEC-51) ; la commission ne porte que sur les produits gardés (DEC-45)."""
    order = shipped([(watch, 2), (bag, 1)], city=thies)
    _deliver(admin_client, order, [(watch, 2), (bag, 0)])
    kept = 2 * watch.price_xof
    expected = kept + thies.transport_fee_xof

    totals = seller_client(seller).get(f"/api/v1/seller/orders/{order.public_id}").json()["totals"]
    assert (totals["products_xof"], totals["transport_xof"], totals["to_announce_xof"]) == (
        kept,
        thies.transport_fee_xof,
        expected,
    )
    assert totals["expected_commission_xof"] == 2 * watch.commission_xof

    full_order = kept + bag.price_xof + thies.transport_fee_xof
    refused = admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-9", "amount_xof": full_order},
        format="json",
    )
    assert refused.json()["error"]["details"] == {
        "expected_xof": expected,
        "received_xof": full_order,
    }

    paid = admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-9", "amount_xof": expected},
        format="json",
    )
    assert paid.json()["status"] == "paid"
    assert Commission.objects.get(order=order).amount_xof == 2 * watch.commission_xof


def test_refused_product_stays_reserved_until_really_back_at_the_depot(
    admin_client, shipped, watch, bag, thies
):
    """DEC-91 : ni la livraison, ni le paiement ne rendent le produit refusé au stock ;
    seul le retour au dépôt le fait, une seule fois."""
    before_order = _stock(bag)
    order = shipped([(watch, 1), (bag, 1)], city=thies)
    reserved = _stock(bag)
    assert reserved == before_order - 1

    _deliver(admin_client, order, [(watch, 1), (bag, 0)])
    assert _stock(bag) == reserved  # chez le transporteur : toujours réservé
    admin_client.post(
        f"{ORDERS}/{order.public_id}/mobile-payment",
        {"wallet": "wave", "provider_reference": "WV-10", "amount_xof": watch.price_xof + 2_500},
        format="json",
    )
    assert _stock(bag) == reserved  # payé, mais pas encore revenu au dépôt

    _refused_return(admin_client, order)
    assert _stock(bag) == reserved + 1  # revenu au dépôt : de nouveau en vente
    _refused_return(admin_client, order)
    assert _stock(bag) == reserved + 1  # pas de double retour
    assert _stock(watch) == 9  # la montre gardée ne revient jamais


# --- Un versement par vendeur et par jour, qui regroupe tout ce qui est dû (DEC-101)


def _pay(client, commissions):
    return client.post(
        "/api/v1/admin/payouts", {"commission_ids": [c.id for c in commissions]}, format="json"
    )


def test_dec101_the_daily_payout_groups_every_due_commission(admin_client, due_commissions):
    first, second = due_commissions(2)

    refused = _pay(admin_client, [first]).json()

    assert refused["error"]["code"] == "all_due_required"
    assert refused["error"]["details"]["missing_commission_ids"] == [second.id]
    assert not Payout.objects.exists()
    assert _pay(admin_client, [first, second]).json()["amount_xof"] == 6_000


def test_dec101_only_one_payout_per_seller_per_day(admin_client, due_commissions, shipped, watch):
    (first,) = due_commissions(1)
    _pay(admin_client, [first])
    (later,) = due_commissions(1)  # encaissée plus tard dans la journée

    refused = _pay(admin_client, [later]).json()
    listed = admin_client.get("/api/v1/admin/commissions?status=due").json()["results"]

    assert refused["error"]["code"] == "daily_payout_exists"
    assert listed[0]["seller"]["paid_today"] is True  # l'écran le dit avant tout clic
    assert Commission.objects.get(pk=later.pk).status == "due"

    Payout.objects.update(created_at=timezone.now() - timedelta(days=1))  # le lendemain
    assert _pay(admin_client, [later]).status_code == 201


def test_dec101_a_failed_transfer_can_be_redone_the_same_day(admin_client, due_commissions):
    (commission,) = due_commissions(1)
    payout = _pay(admin_client, [commission]).json()
    admin_client.post(f"/api/v1/admin/payouts/{payout['id']}/failed")

    again = _pay(admin_client, [commission])

    assert again.status_code == 201
    assert Payout.objects.filter(status="failed").count() == 1
