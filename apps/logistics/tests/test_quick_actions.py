"""Commandes rapides côté admin et employé (DEC-183) : « Étape suivante » et « Livrée et payée »."""

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.commissions.models import Commission
from apps.logistics.models import CashRemittance, MobilePayment
from apps.orders.models import Order
from apps.orders.services import CustomerInfo, OrderLineRequest, create_order, transition

BASE = "/api/v1/admin/orders"


@pytest.fixture
def staff(db):
    user = get_user_model().objects.create_user(
        username="employe@example.com", email="employe@example.com", password="x", role="staff"
    )
    client = APIClient()
    client.force_login(user)
    return client


@pytest.fixture
def new_order(seller, dakar):
    def _make(lines, city=dakar):
        return create_order(
            seller=seller,
            lines=[OrderLineRequest(p.public_id, q) for p, q in lines],
            customer=CustomerInfo("Awa", "+221770000001", "Médina", ""),
            delivery_city_id=city.id,
            client_confirmed=True,
        ).order

    return _make


# --- « Étape suivante » en lot


@pytest.mark.django_db
def test_dec183_next_step_moves_several_orders_at_once(admin_client, new_order, watch):
    first, second = new_order([(watch, 1)]), new_order([(watch, 1)])

    response = admin_client.post(
        f"{BASE}/bulk-next-step",
        {"order_ids": [str(first.public_id), str(second.public_id)]},
        format="json",
    )

    assert response.status_code == 200
    assert [r["ok"] for r in response.json()["results"]] == [True, True]
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.status, second.status) == ("confirmed", "confirmed")
    assert AuditEvent.objects.filter(action="order.transition").count() == 2


@pytest.mark.django_db
def test_dec183_next_step_to_shipping_needs_a_carrier(admin_client, new_order, admin_user, watch):
    order = new_order([(watch, 1)])
    transition(order, "confirmed", actor=admin_user)
    transition(order, "preparing", actor=admin_user)

    without = admin_client.post(
        f"{BASE}/bulk-next-step", {"order_ids": [str(order.public_id)]}, format="json"
    )
    assert without.json()["results"][0] == {
        "id": str(order.public_id),
        "ok": False,
        "code": "carrier_required",
    }

    with_carrier = admin_client.post(
        f"{BASE}/bulk-next-step",
        {"order_ids": [str(order.public_id)], "carrier_kind": "visend_courier"},
        format="json",
    )
    assert with_carrier.json()["results"][0]["ok"] is True
    order.refresh_from_db()
    assert (order.status, order.carrier_kind) == ("shipping", "visend_courier")


@pytest.mark.django_db
def test_dec183_one_refused_order_does_not_block_the_others(admin_client, new_order, watch):
    ok_order = new_order([(watch, 1)])
    cancelled = new_order([(watch, 1)])
    cancelled.status = Order.Status.CANCELLED
    cancelled.save()

    results = admin_client.post(
        f"{BASE}/bulk-next-step",
        {"order_ids": [str(cancelled.public_id), str(ok_order.public_id)]},
        format="json",
    ).json()["results"]

    assert results[0]["code"] == "no_next_step"
    assert results[1]["ok"] is True


@pytest.mark.django_db
def test_dec183_staff_can_use_next_step(staff, new_order, watch):
    order = new_order([(watch, 1)])

    response = staff.post(
        f"{BASE}/bulk-next-step", {"order_ids": [str(order.public_id)]}, format="json"
    )

    assert response.json()["results"][0]["ok"] is True


# --- « Livrée et payée »


@pytest.mark.django_db
def test_dec183_quick_settle_in_dakar_delivers_collects_and_creates_the_commission(
    admin_client, shipped, watch, bag
):
    order = shipped([(watch, 2), (bag, 1)])

    response = admin_client.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")

    assert response.status_code == 200
    order.refresh_from_db()
    assert order.status == "paid"
    remittance = CashRemittance.objects.get(order=order)
    assert remittance.amount_collected_xof == 2 * 15_000 + 22_000 + order.transport_fee_xof
    assert remittance.remitted_at is not None
    assert Commission.objects.get(order=order).amount_xof == 2 * 3_000 + 7_500
    assert all(i.quantity_kept == i.quantity for i in order.items.all())
    assert AuditEvent.objects.filter(action="order.quick_settled").exists()


@pytest.mark.django_db
def test_dec183_quick_settle_outside_dakar_needs_the_payment_reference(
    admin_client, shipped, watch, thies
):
    order = shipped([(watch, 1)], city=thies)

    refused = admin_client.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "payment_reference_required"
    order.refresh_from_db()
    assert order.status == "shipping"  # rien n'a été enregistré

    accepted = admin_client.post(
        f"{BASE}/{order.public_id}/quick-settle",
        {"wallet": "wave", "provider_reference": "WV-123"},
        format="json",
    )
    assert accepted.status_code == 200
    order.refresh_from_db()
    assert order.status == "paid"
    payment = MobilePayment.objects.get(order=order)
    assert payment.amount_xof == 15_000 + order.transport_fee_xof
    assert payment.provider_reference == "WV-123"
    assert Commission.objects.filter(order=order).exists()


@pytest.mark.django_db
def test_dec183_staff_can_use_quick_settle(staff, shipped, watch):
    order = shipped([(watch, 1)])

    response = staff.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")

    assert response.status_code == 200
    order.refresh_from_db()
    assert order.status == "paid"


@pytest.mark.django_db
def test_dec183_quick_settle_is_refused_before_shipping(admin_client, new_order, watch):
    order = new_order([(watch, 1)])

    response = admin_client.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")

    assert response.status_code == 409  # même code que toute étape impossible
    assert response.json()["error"]["code"] == "invalid_transition"


@pytest.mark.django_db
def test_dec183_quick_settle_twice_does_not_pay_twice(admin_client, shipped, watch):
    order = shipped([(watch, 1)])
    admin_client.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")

    second = admin_client.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")

    assert second.status_code == 409
    assert Commission.objects.filter(order=order).count() == 1


@pytest.mark.django_db
def test_dec183_quick_settle_finishes_a_dakar_order_already_delivered(
    admin_client, admin_user, shipped, watch
):
    from apps.logistics.services import record_delivery

    order = shipped([(watch, 1)])
    record_delivery(
        order,
        admin=admin_user,
        outcome="delivered",
        kept={watch.public_id: 1},
        amount_collected_xof=15_000 + order.transport_fee_xof,
    )

    response = admin_client.post(f"{BASE}/{order.public_id}/quick-settle", {}, format="json")

    assert response.status_code == 200
    order.refresh_from_db()
    assert order.status == "paid"
