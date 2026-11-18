"""Liste admin de tous les abonnements (SC-39)."""

from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient

URL = "/api/v1/admin/subscriptions"


def _admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def test_lists_every_validated_seller_with_state_and_last_payment(
    admin_user, approved_seller, make_seller, subscribe
):
    client = _admin(admin_user)
    client.post(
        f"/api/v1/admin/sellers/{approved_seller.public_id}/subscriptions",
        {"level": 2, "months": 1, "start": "now", "method": "wave", "reference": "WV-L1"},
        format="json",
    )
    now = timezone.now()
    expired = make_seller(
        full_name="Binta Expirée", status="approved", reviewed_by=admin_user, reviewed_at=now
    )
    subscribe(
        expired,
        1,
        starts_at=now - timedelta(days=40),
        ends_at=now - timedelta(days=10),
        status="expired",
    )
    make_seller(full_name="En attente")  # pas encore validé : absent

    rows = client.get(URL).json()
    expired_only = client.get(f"{URL}?state=expired").json()

    assert [r["full_name"] for r in rows] == ["Binta Expirée", approved_seller.full_name]
    mine = rows[1]
    assert (mine["level"], mine["state"]) == (2, "active")
    assert mine["last_payment"]["reference"] == "WV-L1"
    assert mine["last_payment"]["amount_xof"] == 14_900
    assert [r["state"] for r in expired_only] == ["expired"]


def test_sellers_cannot_list_subscriptions(seller, seller_client):
    assert seller_client(seller).get(URL).status_code == 403
