"""DEC-157 : bienvenue au premier abonnement activé (e-mail une seule fois, puis écran)."""

import pytest
from django.core import mail

from apps.subscriptions.services import activate_subscription
from apps.subscriptions.tests.test_saspay_payment import gateway  # noqa: F401

ACCESS = "/api/v1/seller/access"
SEEN = "/api/v1/seller/welcome/seen"


def _activate(seller, admin, ref, level=1, start="now"):
    return activate_subscription(
        seller, admin=admin, level=level, months=1, start=start, method="wave", reference=ref
    )


@pytest.mark.django_db
def test_dec157_the_first_activation_sends_one_welcome_email(
    approved_seller, admin_user, django_capture_on_commit_callbacks
):
    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()

    with django_capture_on_commit_callbacks(execute=True):
        _activate(approved_seller, admin_user, "WAVE-1", level=2)

    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["awa@example.com"]
    assert "Niveau 2 est activé" in message.subject
    assert "Mes formations" in message.body
    assert "sans limite de commandes" in message.body
    assert "/app" in message.body
    approved_seller.refresh_from_db()
    assert approved_seller.welcome_email_sent_at is not None


@pytest.mark.django_db
def test_dec157_a_renewal_sends_no_welcome_email(
    approved_seller, admin_user, django_capture_on_commit_callbacks
):
    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    with django_capture_on_commit_callbacks(execute=True):
        _activate(approved_seller, admin_user, "WAVE-1")
    with django_capture_on_commit_callbacks(execute=True):
        _activate(approved_seller, admin_user, "WAVE-2", start="after_current")

    assert len(mail.outbox) == 1  # seulement la première fois


@pytest.mark.django_db
def test_dec157_the_welcome_shows_once_on_screen(
    approved_seller, admin_user, seller_client, django_capture_on_commit_callbacks
):
    client = seller_client(approved_seller)
    assert client.get(ACCESS).json()["show_welcome"] is False  # pas encore abonné

    with django_capture_on_commit_callbacks(execute=True):
        _activate(approved_seller, admin_user, "WAVE-1")
    assert client.get(ACCESS).json()["show_welcome"] is True

    assert client.post(SEEN).status_code == 204
    assert client.get(ACCESS).json()["show_welcome"] is False


@pytest.mark.django_db
def test_dec157_an_online_payment_also_sends_the_welcome(
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    seller_client(approved_seller).post(
        "/api/v1/seller/subscriptions/checkout", {"level": 1}, format="json"
    )
    gateway["sessions"]["sess-1"] = {"status": "PAID", "transaction_status": "SUCCESS"}

    with django_capture_on_commit_callbacks(execute=True):
        assert (
            seller_client(approved_seller).post("/api/v1/seller/subscriptions/sync").status_code
            == 204
        )

    assert len(mail.outbox) == 1
    assert "Félicitations" in mail.outbox[0].subject
