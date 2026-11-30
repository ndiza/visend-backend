"""Retour client après paiement (DEC-126) : stock, commission annulée ou retenue."""

from apps.audit.models import AuditEvent
from apps.commissions.models import Commission, SellerCharge

ORDERS = "/api/v1/admin/orders"


def _paid(client, shipped, watch, quantity=2):
    order = shipped([(watch, quantity)])
    client.post(
        f"{ORDERS}/{order.public_id}/delivery",
        {
            "outcome": "delivered",
            "kept": [{"product_id": str(watch.public_id), "quantity": quantity}],
            "amount_collected_xof": watch.price_xof * quantity + order.transport_fee_xof,
        },
        format="json",
    )
    client.post(f"{ORDERS}/{order.public_id}/cash-remittance")
    return order


def _return(client, order, product, quantity):
    return client.post(
        f"{ORDERS}/{order.public_id}/customer-return",
        {"items": [{"product_id": str(product.public_id), "quantity": quantity}]},
        format="json",
    )


def _stock(product):
    product.refresh_from_db()
    return product.stock_available


def test_dec126_return_before_payout_cancels_that_part_of_the_commission(
    admin_client, shipped, watch
):
    order = _paid(admin_client, shipped, watch)  # 2 × 3 000 de commission
    stock_before = _stock(watch)

    response = _return(admin_client, order, watch, 1)

    assert response.status_code == 200
    commission = Commission.objects.get(order=order)
    assert (commission.amount_xof, commission.deducted_xof, commission.net_xof) == (
        6_000,
        3_000,
        3_000,
    )
    assert _stock(watch) == stock_before + 1
    assert not SellerCharge.objects.filter(order=order).exists()
    assert AuditEvent.objects.filter(action="order.customer_returned").exists()


def test_dec126_return_after_payout_becomes_a_deduction_on_next_commissions(
    admin_client, shipped, watch
):
    order = _paid(admin_client, shipped, watch)
    commission = Commission.objects.get(order=order)
    payout = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.id]}, format="json"
    ).json()
    admin_client.post(
        f"/api/v1/admin/payouts/{payout['id']}/succeeded",
        {"provider_reference": "W-1"},
        format="json",
    )

    _return(admin_client, order, watch, 2)

    charge = SellerCharge.objects.get(order=order, reason="customer_return")
    assert (charge.amount_xof, charge.remaining_xof) == (6_000, 6_000)
    # La retenue s'applique à la prochaine commande payée.
    _paid(admin_client, shipped, watch, quantity=1)
    charge.refresh_from_db()
    assert charge.remaining_xof == 3_000


def test_dec126_cannot_return_more_than_kept_nor_before_payment(admin_client, shipped, watch):
    unpaid = shipped([(watch, 1)])
    assert _return(admin_client, unpaid, watch, 1).json()["error"]["code"] == "not_paid_yet"

    order = _paid(admin_client, shipped, watch)
    assert _return(admin_client, order, watch, 3).json()["error"]["code"] == "too_many_returned"
    assert _return(admin_client, order, watch, 2).status_code == 200
    assert _return(admin_client, order, watch, 1).json()["error"]["code"] == "too_many_returned"
