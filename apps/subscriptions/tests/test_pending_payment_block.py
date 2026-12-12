"""DEC-166 (PD-64, choix C) : un nouveau paiement d'abonnement est refusé tant qu'un autre
est en attente pour le même vendeur, en ligne comme à l'admin."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.tests.test_saspay_payment import CHECKOUT, gateway  # noqa: F401


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def _admin_activate(admin, seller, level=2):
    return admin.post(
        f"/api/v1/admin/sellers/{seller.public_id}/subscriptions",
        {"level": level, "months": 1, "start": "now", "method": "wave", "reference": "WV-1"},
        format="json",
    )


@pytest.mark.django_db
def test_dec166_a_second_checkout_is_refused_while_the_first_is_pending(
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
):
    client = seller_client(approved_seller)
    assert client.post(CHECKOUT, {"level": 1}, format="json").status_code == 201

    second = client.post(CHECKOUT, {"level": 3}, format="json")

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "payment_pending"
    assert len(gateway["created"]) == 1  # aucune 2e session créée chez SasPay
    assert SubscriptionPayment.objects.filter(subscription__seller=approved_seller).count() == 1


@pytest.mark.django_db
def test_dec166_an_expired_session_is_reread_and_no_longer_blocks(
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
):
    client = seller_client(approved_seller)
    client.post(CHECKOUT, {"level": 1}, format="json")
    gateway["sessions"]["sess-1"] = {"status": "EXPIRED", "transaction_status": "FAILED"}

    second = client.post(CHECKOUT, {"level": 3}, format="json")

    assert second.status_code == 201
    assert len(gateway["created"]) == 2


@pytest.mark.django_db
def test_dec166_a_failed_but_retryable_session_still_blocks(
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
):
    """Une session « FAILED » n'est pas terminale (le vendeur peut encore « Réessayer ») :
    elle bloque toujours, sinon les deux paiements pourraient réussir."""
    client = seller_client(approved_seller)
    client.post(CHECKOUT, {"level": 1}, format="json")
    gateway["sessions"]["sess-1"] = {"status": "FAILED", "transaction_status": "FAILED"}

    assert client.post(CHECKOUT, {"level": 3}, format="json").status_code == 409


@pytest.mark.django_db
def test_dec166_a_pending_payment_older_than_the_reread_window_does_not_block(
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
):
    client = seller_client(approved_seller)
    client.post(CHECKOUT, {"level": 1}, format="json")
    SubscriptionPayment.objects.update(created_at=timezone.now() - timedelta(days=3))

    assert client.post(CHECKOUT, {"level": 3}, format="json").status_code == 201


@pytest.mark.django_db
def test_dec166_the_admin_cannot_activate_while_an_online_payment_is_pending(
    admin,
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 1}, format="json")

    response = _admin_activate(admin, approved_seller)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "payment_pending"
    assert not Subscription.objects.filter(
        seller=approved_seller, status=Subscription.Status.ACTIVE
    ).exists()


@pytest.mark.django_db
def test_dec166_the_admin_can_activate_when_nothing_is_pending(admin, approved_seller):
    assert _admin_activate(admin, approved_seller).status_code == 201
