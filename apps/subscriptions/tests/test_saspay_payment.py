"""Paiement en ligne des abonnements par SasPay (DEC-133). SasPay est simulé."""

import hashlib
import hmac
import json
import time

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import SellerProfile
from apps.audit.models import AuditEvent
from apps.integrations import saspay
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.selectors import catalog_access_for

CHECKOUT = "/api/v1/seller/subscriptions/checkout"
SYNC = "/api/v1/seller/subscriptions/sync"
WEBHOOK = "/api/v1/webhooks/saspay"
SECRET = "secret-saspay-de-test"


@pytest.fixture
def gateway(settings, monkeypatch):
    """SasPay simulé : sessions créées et état renvoyé par session_status."""
    settings.PAYMENT_PROVIDER = "saspay"
    settings.SASPAY_API_KEY = "sk_test_cle"
    settings.SASPAY_WEBHOOK_SECRET = SECRET
    settings.SASPAY_BASE_URL = saspay.SANDBOX_URL
    state = {"sessions": {}, "created": []}

    def fake_create(**kwargs):
        session_id = f"sess-{len(state['created']) + 1}"
        state["created"].append(kwargs)
        state["sessions"][session_id] = {"status": "PENDING", "transaction_status": "PENDING"}
        return {"link": f"https://pay.saspay.me/{session_id}", "session_id": session_id}

    def fake_status(session_id):
        return {**state["sessions"][session_id], "transaction_id": "tx-1"}

    monkeypatch.setattr(saspay, "create_checkout", fake_create)
    monkeypatch.setattr(saspay, "session_status", fake_status)
    return state


def _signed(payload, *, secret=SECRET, ts=None):
    raw = json.dumps(payload).encode()
    ts = str(ts if ts is not None else int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return APIClient().post(
        WEBHOOK,
        raw,
        content_type="application/json",
        HTTP_X_WEBHOOK_SIGNATURE=sig,
        HTTP_X_WEBHOOK_TIMESTAMP=ts,
    )


def _event(tx_id="tx-1", event="transaction.success"):
    return {"event": event, "data": {"id": tx_id, "status": "SUCCESS", "currency": "XOF"}}


# --- Adaptateur (sans base de données)


def test_dec133_a_test_key_is_refused_on_the_production_host(settings):
    settings.SASPAY_API_KEY = "sk_test_cle"
    settings.SASPAY_WEBHOOK_SECRET = SECRET
    settings.SASPAY_BASE_URL = saspay.PRODUCTION_URL
    with pytest.raises(saspay.SaspayUnavailableError, match="vrai argent"):
        saspay.session_status("sess-1")


def test_dec133_the_webhook_signature_is_checked(settings):
    settings.SASPAY_WEBHOOK_SECRET = SECRET
    raw = b'{"event":"transaction.success"}'
    ts = str(int(time.time()))
    good = hmac.new(SECRET.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()

    assert saspay.webhook_is_authentic(
        {"X-Webhook-Signature": good, "X-Webhook-Timestamp": ts}, raw
    )
    assert not saspay.webhook_is_authentic(
        {"X-Webhook-Signature": good, "X-Webhook-Timestamp": ts}, raw + b" "
    )
    old = str(int(time.time()) - 600)
    old_sig = hmac.new(SECRET.encode(), old.encode() + b"." + raw, hashlib.sha256).hexdigest()
    assert not saspay.webhook_is_authentic(
        {"X-Webhook-Signature": old_sig, "X-Webhook-Timestamp": old}, raw
    )
    assert not saspay.webhook_is_authentic({}, raw)


# --- Parcours complet


@pytest.mark.django_db
def test_dec133_pay_with_saspay_then_the_signed_webhook_activates(
    approved_seller, seller_client, gateway
):
    response = seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    assert response.status_code == 201
    assert response.json()["checkout_url"] == "https://pay.saspay.me/sess-1"
    assert gateway["created"][0]["amount_xof"] == 14_900
    assert gateway["created"][0]["return_url"].endswith("/app/abonnement?paiement=ok")
    payment = SubscriptionPayment.objects.get()
    assert (payment.provider, payment.provider_reference) == ("saspay", "sess-1")
    # DEC-178 : seul MoneyFusion a des frais dans le code (SasPay : réglé côté compte, DEC-171).
    assert (payment.fee_xof, payment.total_xof) == (None, None)

    gateway["sessions"]["sess-1"] = {"status": "PAID", "transaction_status": "SUCCESS"}
    assert _signed(_event()).status_code == 200

    access = catalog_access_for(approved_seller)
    assert (access.subscription_state, access.level) == ("active", 2)
    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert AuditEvent.objects.filter(action="subscription.paid_online").exists()


@pytest.mark.django_db
def test_dec133_a_webhook_alone_never_activates_an_unpaid_session(
    approved_seller, seller_client, gateway
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    # Avis authentique mais SasPay dit « pas payé » : rien n'est activé.
    assert _signed(_event()).status_code == 200

    assert SubscriptionPayment.objects.get().status == "pending"
    assert catalog_access_for(approved_seller).subscription_state == "none"


@pytest.mark.django_db
def test_dec133_a_forged_or_replayed_webhook_has_no_effect(approved_seller, seller_client, gateway):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["sessions"]["sess-1"] = {"status": "PAID", "transaction_status": "SUCCESS"}

    assert _signed(_event(), secret="mauvais").status_code == 200  # ignoré, sans effet
    assert SubscriptionPayment.objects.get().status == "pending"

    _signed(_event())
    _signed(_event())  # rejoué
    assert Subscription.objects.filter(status="active").count() == 1


@pytest.mark.django_db
def test_dec133_an_expired_session_cancels_the_request(approved_seller, seller_client, gateway):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["sessions"]["sess-1"] = {"status": "EXPIRED", "transaction_status": "FAILED"}

    _signed(_event(event="transaction.failed"))

    assert SubscriptionPayment.objects.get().status == "failed"
    assert Subscription.objects.get().status == "cancelled"


@pytest.mark.django_db
def test_dec133_back_from_checkout_the_seller_sync_reads_only_their_payments(
    approved_seller, seller_client, gateway, make_seller, admin_user
):
    other = make_seller(phone="+221770000099")
    from django.utils import timezone

    other.status = SellerProfile.Status.APPROVED
    other.reviewed_by, other.reviewed_at = admin_user, timezone.now()
    other.save()
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    seller_client(other).post(CHECKOUT, {"level": 1}, format="json")
    gateway["sessions"]["sess-1"]["status"] = "PAID"
    gateway["sessions"]["sess-1"]["transaction_status"] = "SUCCESS"
    gateway["sessions"]["sess-2"]["status"] = "PAID"
    gateway["sessions"]["sess-2"]["transaction_status"] = "SUCCESS"

    assert seller_client(approved_seller).post(SYNC).status_code == 204

    assert catalog_access_for(approved_seller).subscription_state == "active"
    other_payment = SubscriptionPayment.objects.get(provider_reference="sess-2")
    assert other_payment.status == "pending"  # l'autre vendeur n'est pas touché


@pytest.mark.django_db
def test_dec168_an_upgrade_through_saspay_charges_only_the_prorated_difference(
    approved_seller, seller_client, gateway, subscribe
):
    """DEC-168 (reprend DEC-130) : le montant envoyé à SasPay pour une montée de niveau est
    seulement la différence de prix mensuel au prorata du temps restant, jamais le prix plein
    du niveau choisi."""
    subscribe(approved_seller, 2)
    plan3_price_xof = 19_900

    seller_client(approved_seller).post(CHECKOUT, {"level": 3}, format="json")

    amount = gateway["created"][0]["amount_xof"]
    assert 0 < amount < plan3_price_xof


@pytest.mark.django_db
def test_dec133_without_saspay_keys_online_payment_is_off(approved_seller, seller_client, settings):
    settings.PAYMENT_PROVIDER = "saspay"
    settings.SASPAY_API_KEY = ""

    access = seller_client(approved_seller).get("/api/v1/seller/access").json()
    response = seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    assert access["online_payment"] is False
    assert response.status_code == 503


@pytest.mark.django_db
def test_dec133_any_unsigned_call_gets_200_without_any_effect(
    approved_seller, seller_client, gateway
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["sessions"]["sess-1"] = {"status": "PAID", "transaction_status": "SUCCESS"}

    response = APIClient().post(
        WEBHOOK, {"event": "webhook.test", "data": {}}, format="json"
    )  # non signé, comme à la création du webhook

    assert response.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"  # rien n'a été activé
    unsigned_real_looking = APIClient().post(
        WEBHOOK, {"event": "transaction.success", "data": {"id": "tx-9"}}, format="json"
    )
    assert unsigned_real_looking.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"
