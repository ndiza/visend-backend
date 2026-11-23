"""Paiement en ligne des abonnements par Bictorys (DEC-124). Bictorys est simulé."""

import hashlib
import hmac
import json
import time

import pytest
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.integrations import bictorys
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.selectors import catalog_access_for

CHECKOUT = "/api/v1/seller/subscriptions/checkout"
WEBHOOK = "/api/v1/webhooks/bictorys"
SECRET = "secret-de-test"


@pytest.fixture
def online(settings, monkeypatch):
    settings.BICTORYS_API_KEY = "cle-de-test"
    settings.BICTORYS_WEBHOOK_SECRET = SECRET
    sent = {}

    def fake_checkout(**kwargs):
        sent.update(kwargs)
        return {"link": "https://checkout.test.bictorys.com/xyz", "charge_id": "c1"}

    monkeypatch.setattr(bictorys, "create_checkout", fake_checkout)
    return sent


def _start(seller_client, seller, level=2):
    return seller_client(seller).post(CHECKOUT, {"level": level}, format="json")


def _notify(payload, *, secret=SECRET, hmac_mode=False):
    raw = json.dumps(payload).encode()
    headers = {}
    if hmac_mode:
        ts = str(int(time.time() * 1000))
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
        headers = {"HTTP_X_WEBHOOK_SIGNATURE": sig, "HTTP_X_WEBHOOK_TIMESTAMP": ts}
    else:
        headers = {"HTTP_X_SECRET_KEY": secret}
    return APIClient().post(WEBHOOK, raw, content_type="application/json", **headers)


def _paid(reference, amount=14_900, event="evt-1", status="succeeded", currency="XOF"):
    return {
        "id": event,
        "status": status,
        "pspName": "wave_money",
        "amount": amount,
        "currency": currency,
        "paymentReference": reference,
        "timestamp": "2026-11-23 10:00:00.1",
    }


@pytest.mark.django_db
def test_dec124_pay_online_then_the_webhook_activates_one_month(
    approved_seller, seller_client, online
):
    response = _start(seller_client, approved_seller)

    assert response.status_code == 201
    assert response.json()["checkout_url"].startswith("https://checkout")
    assert online["amount_xof"] == 14_900
    payment = SubscriptionPayment.objects.get()
    assert payment.status == "pending"
    assert catalog_access_for(approved_seller).subscription_state == "trial"  # pas encore payé

    assert _notify(_paid(payment.provider_reference)).status_code == 200

    access = catalog_access_for(approved_seller)
    assert (access.subscription_state, access.level) == ("active", 2)
    payment.refresh_from_db()
    assert payment.status == "succeeded" and payment.paid_at is not None
    assert AuditEvent.objects.filter(action="subscription.paid_online").exists()


@pytest.mark.django_db
def test_a_replayed_or_forged_webhook_has_no_effect(approved_seller, seller_client, online):
    _start(seller_client, approved_seller)
    reference = SubscriptionPayment.objects.get().provider_reference

    assert _notify(_paid(reference), secret="mauvais").status_code == 401
    assert _notify(_paid(reference, amount=100)).status_code == 200  # montant falsifié
    assert SubscriptionPayment.objects.get().status == "pending"

    _notify(_paid(reference, event="evt-2"), hmac_mode=True)
    _notify(_paid(reference, event="evt-2"), hmac_mode=True)  # rejoué
    assert Subscription.objects.filter(status="active").count() == 1


@pytest.mark.django_db
def test_a_failed_payment_cancels_the_request(approved_seller, seller_client, online):
    _start(seller_client, approved_seller)
    reference = SubscriptionPayment.objects.get().provider_reference

    _notify(_paid(reference, status="failed"))

    assert SubscriptionPayment.objects.get().status == "failed"
    assert Subscription.objects.get().status == "cancelled"


@pytest.mark.django_db
def test_renewing_the_same_level_continues_after_the_current_period(
    approved_seller, subscribe, seller_client, online
):
    current = subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=2)
    reference = SubscriptionPayment.objects.get(provider="bictorys").provider_reference

    _notify(_paid(reference))

    renewed = Subscription.objects.get(payments__provider_reference=reference)
    assert renewed.starts_at == current.ends_at


@pytest.mark.django_db
def test_without_keys_online_payment_is_unavailable(approved_seller, seller_client, settings):
    settings.BICTORYS_API_KEY = ""

    response = _start(seller_client, approved_seller)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "online_payment_unavailable"
    access = seller_client(approved_seller).get("/api/v1/seller/access").json()
    assert access["online_payment"] is False
