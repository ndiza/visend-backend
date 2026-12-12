"""Historique de facturation du vendeur (page « Mon abonnement »)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.subscriptions.models import SubscriptionPayment

URL = "/api/v1/seller/subscriptions"


@pytest.mark.django_db
def test_the_seller_sees_only_their_own_history(make_seller, subscribe, seller_client):
    awa, other = make_seller(), make_seller()
    now = timezone.now()
    old = subscribe(
        awa,
        1,
        starts_at=now - timedelta(days=60),
        ends_at=now - timedelta(days=30),
        status="expired",
    )
    SubscriptionPayment.objects.create(
        subscription=old,
        provider="wave",
        provider_reference="REF-INTERNE",
        amount_xof=9_900,
        status="succeeded",
        paid_at=now - timedelta(days=60),
    )
    subscribe(awa, 2)
    subscribe(other, 4)

    body = seller_client(awa).get(URL).json()

    assert [row["level"] for row in body] == [2, 1]  # plus récent d'abord
    assert body[1]["status"] == "expired"
    receipt = body[1]["payments"][0]
    assert (receipt["amount_xof"], receipt["provider"]) == (9_900, "wave")
    assert receipt["receipt_number"].startswith("AD-")  # DEC-125 : numéro de reçu
    # Isolation et aucune référence interne.
    assert all(row["level"] != 4 for row in body)
    assert "REF-INTERNE" not in str(body)


@pytest.mark.django_db
def test_history_is_for_sellers_only(admin_user):
    assert APIClient().get(URL).status_code == 403
    client = APIClient()
    client.force_login(admin_user)
    assert client.get(URL).status_code == 403


# --- L2-B-19 (DEC-161/165-1, H-13) : une période remplacée apparaît « terminée » au changement -


@pytest.mark.django_db
def test_L2_B_19_a_replaced_period_shows_its_replaced_at_in_the_history(
    approved_seller, subscribe, seller_client
):
    now = timezone.now()
    replaced = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    replaced.status = "replaced"
    replaced.replaced_at = now
    replaced.save(update_fields=["status", "replaced_at"])
    subscribe(approved_seller, 3, starts_at=now, ends_at=now + timedelta(days=30))

    body = seller_client(approved_seller).get(URL).json()

    row = next(r for r in body if r["level"] == 1)
    assert row["status"] == "replaced"
    assert row["replaced_at"] is not None
