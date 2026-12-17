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
def test_dec178_a_receipt_shows_the_fee_and_total_when_recorded(
    approved_seller, subscribe, seller_client
):
    """DEC-178 : un paiement MoneyFusion avec frais enregistrés affiche prix, frais et total ;
    un paiement sans frais (SasPay/Bictorys, ou MoneyFusion créé avant ce changement) retombe
    sur ``fee_xof = 0`` et ``total_xof = amount_xof`` (jamais un champ manquant)."""
    now = timezone.now()
    # Un seul abonnement « actif » à la fois (contrainte) : le premier est déjà terminé.
    sub = subscribe(
        approved_seller,
        1,
        starts_at=now - timedelta(days=60),
        ends_at=now - timedelta(days=30),
        status="expired",
    )
    SubscriptionPayment.objects.create(
        subscription=sub,
        provider="moneyfusion",
        provider_reference="token-with-fee",
        amount_xof=9_900,
        fee_xof=307,
        total_xof=10_207,
        status="succeeded",
        paid_at=timezone.now(),
    )
    legacy = subscribe(approved_seller, 2)
    SubscriptionPayment.objects.create(
        subscription=legacy,
        provider="moneyfusion",
        provider_reference="token-no-fee",
        amount_xof=14_900,
        status="succeeded",
        paid_at=timezone.now(),
    )

    body = seller_client(approved_seller).get(URL).json()

    with_fee = next(r for r in body if r["level"] == 1)["payments"][0]
    assert (with_fee["amount_xof"], with_fee["fee_xof"], with_fee["total_xof"]) == (
        9_900,
        307,
        10_207,
    )
    without_fee = next(r for r in body if r["level"] == 2)["payments"][0]
    assert (without_fee["amount_xof"], without_fee["fee_xof"], without_fee["total_xof"]) == (
        14_900,
        0,
        14_900,
    )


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
