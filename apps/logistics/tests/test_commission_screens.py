"""Commissions : vue vendeur (SC-17) et commissions à verser (SC-38)."""

from apps.accounts.models import SellerProfile
from apps.commissions.models import Commission, Payout

ORDERS = "/api/v1/admin/orders"


def _paid_order(admin_client, shipped, lines, kept):
    order = shipped(lines)
    amount = sum(p.price_xof * q for p, q in kept) + order.transport_fee_xof  # DEC-134
    admin_client.post(
        f"{ORDERS}/{order.public_id}/delivery",
        {
            "outcome": "delivered",
            "kept": [{"product_id": str(p.public_id), "quantity": q} for p, q in kept],
            "amount_collected_xof": amount,
        },
        format="json",
    )
    admin_client.post(f"{ORDERS}/{order.public_id}/cash-remittance")
    return Commission.objects.get(order=order)


def test_admin_sees_destination_account_holder_and_kept_lines(
    admin_client, shipped, watch, bag, seller
):
    _paid_order(admin_client, shipped, [(watch, 2), (bag, 1)], [(watch, 2), (bag, 0)])

    item = admin_client.get("/api/v1/admin/commissions?status=due").json()["results"][0]

    # DEC-158 : `hold_until` (compte de versement modifié il y a moins de 72 h) ajouté au payout.
    assert item["seller"]["payout"] == {
        "wallet": "wave",
        "phone": "+221770000001",
        "account_name": "Vendeur",
        "hold_until": None,
    }
    assert item["seller"]["frozen"] is False
    assert item["lines"] == [
        {
            "product_name": "Montre",
            "quantity_kept": 2,
            "unit_commission_xof": watch.commission_xof,
            "commission_xof": 2 * watch.commission_xof,
        }
    ]
    assert item["amount_xof"] == 2 * watch.commission_xof


def test_batch_payout_then_success_with_reference_marks_commissions_paid(
    admin_client, shipped, watch, seller
):
    first = _paid_order(admin_client, shipped, [(watch, 1)], [(watch, 1)])
    second = _paid_order(admin_client, shipped, [(watch, 1)], [(watch, 1)])

    payout = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [first.pk, second.pk]}, format="json"
    ).json()
    assert payout["amount_xof"] == first.net_xof + second.net_xof
    assert payout["commissions_count"] == 2
    assert payout["seller"]["account_name"] == "Vendeur"

    done = admin_client.post(
        f"/api/v1/admin/payouts/{payout['id']}/succeeded",
        {"provider_reference": "WV-PAY-1"},
        format="json",
    )

    assert done.json()["status"] == "succeeded"
    assert set(Commission.objects.values_list("status", flat=True)) == {"paid"}


def test_failed_payout_puts_commissions_back_to_pay(admin_client, shipped, watch, seller):
    commission = _paid_order(admin_client, shipped, [(watch, 1)], [(watch, 1)])
    payout = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.pk]}, format="json"
    ).json()

    admin_client.post(f"/api/v1/admin/payouts/{payout['id']}/failed")

    commission.refresh_from_db()
    assert commission.status == "due"
    assert (
        admin_client.get("/api/v1/admin/payouts?status=failed").json()["results"][0]["id"]
        == payout["id"]
    )


def test_suspended_seller_commissions_are_shown_frozen_and_cannot_be_paid(
    admin_client, shipped, watch, seller
):
    commission = _paid_order(admin_client, shipped, [(watch, 1)], [(watch, 1)])
    seller.status = SellerProfile.Status.SUSPENDED
    seller.review_note = "Contrôle"
    seller.save()

    item = admin_client.get("/api/v1/admin/commissions?status=due").json()["results"][0]
    refused = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.pk]}, format="json"
    )

    assert item["seller"]["frozen"] is True
    assert refused.json()["error"]["code"] == "seller_suspended"
    assert Payout.objects.count() == 0


def test_seller_sees_only_own_payouts(
    admin_client, shipped, watch, seller, seller_client, make_seller
):
    commission = _paid_order(admin_client, shipped, [(watch, 1)], [(watch, 1)])
    admin_client.post("/api/v1/admin/payouts", {"commission_ids": [commission.pk]}, format="json")
    other = make_seller()

    mine = seller_client(seller).get("/api/v1/seller/payouts").json()["results"]
    theirs = seller_client(other).get("/api/v1/seller/payouts").json()["results"]

    assert [p["amount_xof"] for p in mine] == [commission.net_xof]
    assert theirs == []
