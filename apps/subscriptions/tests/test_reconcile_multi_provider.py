"""Correction du 14/12/2026 (incident de production) : après un changement de
`PAYMENT_PROVIDER` (ex. `saspay` -> `moneyfusion`), un paiement laissé « en attente » chez
l'ancien prestataire doit encore pouvoir se clôturer ou s'activer. `start_checkout`, la
commande planifiée `reconcile_saspay_payments` et la synchronisation vendeur relisent
désormais CHAQUE prestataire configuré (SasPay et/ou MoneyFusion), pas seulement celui actif
(``apps.subscriptions.online.reconcile_pending_payments``)."""

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.integrations import moneyfusion, saspay
from apps.subscriptions import online
from apps.subscriptions.models import Subscription, SubscriptionPayment

CHECKOUT = "/api/v1/seller/subscriptions/checkout"
SYNC = "/api/v1/seller/subscriptions/sync"


@pytest.fixture
def both_providers(settings, monkeypatch):
    """SasPay et MoneyFusion tous les deux configurés et simulés, indépendamment du
    prestataire actif (`PAYMENT_PROVIDER`)."""
    settings.SASPAY_API_KEY = "sk_test_cle"
    settings.SASPAY_WEBHOOK_SECRET = "secret-de-test"
    settings.SASPAY_BASE_URL = saspay.SANDBOX_URL
    settings.MONEYFUSION_API_URL = "https://pay.moneyfusion.net/api/v1/marchand-test/money"
    state = {
        "saspay_sessions": {},
        "saspay_created": [],
        "moneyfusion_tokens": {},
        "moneyfusion_created": [],
    }

    def saspay_create(**kwargs):
        session_id = f"sess-{len(state['saspay_created']) + 1}"
        state["saspay_created"].append(kwargs)
        state["saspay_sessions"][session_id] = {
            "status": "PENDING",
            "transaction_status": "PENDING",
        }
        return {"link": f"https://pay.saspay.me/{session_id}", "session_id": session_id}

    def saspay_status(session_id):
        return {**state["saspay_sessions"][session_id], "transaction_id": "tx-1"}

    def moneyfusion_create(**kwargs):
        token = f"token-{len(state['moneyfusion_created']) + 1}"
        state["moneyfusion_created"].append(kwargs)
        state["moneyfusion_tokens"][token] = {"status": "pending", "amount": None, "method": ""}
        return {"link": f"https://pay.moneyfusion.net/{token}", "token": token}

    def moneyfusion_status(token):
        return state["moneyfusion_tokens"][token]

    monkeypatch.setattr(saspay, "create_checkout", saspay_create)
    monkeypatch.setattr(saspay, "session_status", saspay_status)
    monkeypatch.setattr(moneyfusion, "create_checkout", moneyfusion_create)
    monkeypatch.setattr(moneyfusion, "payment_status", moneyfusion_status)
    return state


@pytest.mark.django_db
def test_dec182_a_new_moneyfusion_payment_is_allowed_while_an_old_saspay_payment_is_abandoned(
    settings, approved_seller, seller_client, both_providers
):
    """DEC-182 : un paiement abandonné ne bloque jamais. SasPay actif au moment du premier
    paiement (laissé en attente, jamais payé), puis `PAYMENT_PROVIDER` passe à MoneyFusion : le
    vendeur peut payer tout de suite, sans attendre la relecture de l'ancien paiement (qui
    reste en attente jusqu'à la commande planifiée ou l'ouverture de « Mon abonnement »)."""
    settings.PAYMENT_PROVIDER = "saspay"
    client = seller_client(approved_seller)
    first = client.post(CHECKOUT, {"level": 1}, format="json")
    assert first.status_code == 201
    first_payment = SubscriptionPayment.objects.get()
    both_providers["saspay_sessions"][first_payment.provider_reference] = {
        "status": "EXPIRED",
        "transaction_status": "FAILED",
    }

    settings.PAYMENT_PROVIDER = "moneyfusion"
    second = client.post(CHECKOUT, {"level": 1}, format="json")

    assert second.status_code == 201
    assert len(both_providers["moneyfusion_created"]) == 1
    first_payment.refresh_from_db()
    assert first_payment.status == "pending"  # pas relu à cette occasion : relu ailleurs


@pytest.mark.django_db
def test_dec182_a_saspay_payment_still_open_no_longer_blocks_a_new_moneyfusion_payment(
    settings, approved_seller, seller_client, both_providers
):
    """DEC-182 (remplace DEC-166) : même si le paiement SasPay laissé en attente est encore
    ouvert chez SasPay (ni payé, ni expiré, ni annulé), un nouveau paiement est accepté sans
    attendre, même après le passage à MoneyFusion."""
    settings.PAYMENT_PROVIDER = "saspay"
    client = seller_client(approved_seller)
    assert client.post(CHECKOUT, {"level": 1}, format="json").status_code == 201

    settings.PAYMENT_PROVIDER = "moneyfusion"
    second = client.post(CHECKOUT, {"level": 1}, format="json")

    assert second.status_code == 201
    assert len(both_providers["moneyfusion_created"]) == 1


@pytest.mark.django_db
def test_an_unconfigured_saspay_is_ignored_without_error(
    settings, approved_seller, seller_client, monkeypatch
):
    """SasPay non configuré (pas de clé) : il est ignoré sans erreur, seul MoneyFusion est
    relu."""
    settings.PAYMENT_PROVIDER = "moneyfusion"
    settings.SASPAY_API_KEY = ""
    settings.MONEYFUSION_API_URL = "https://pay.moneyfusion.net/api/v1/marchand-test/money"

    def must_not_be_called(reference):
        raise AssertionError("SasPay n'est pas configuré : il ne doit jamais être appelé")

    monkeypatch.setattr(saspay, "session_status", must_not_be_called)
    monkeypatch.setattr(moneyfusion, "payment_status", lambda token: {"status": "pending"})

    outcomes = online.reconcile_pending_payments(approved_seller)

    assert outcomes == {"moneyfusion": []}


@pytest.mark.django_db
def test_the_command_reads_both_providers_when_both_are_configured(
    settings, approved_seller, make_seller, admin_user, seller_client, both_providers, capsys
):
    """Un vendeur a un paiement SasPay payé, un autre un paiement MoneyFusion payé : la
    commande active les deux en une seule passe, et nomme chaque prestataire dans son
    message."""
    other = make_seller(phone="+221770000098")
    other.status = online.SellerProfile.Status.APPROVED
    other.reviewed_by, other.reviewed_at = admin_user, timezone.now()
    other.save()

    settings.PAYMENT_PROVIDER = "saspay"
    seller_client(approved_seller).post(CHECKOUT, {"level": 1}, format="json")
    saspay_payment = SubscriptionPayment.objects.get(provider="saspay")
    both_providers["saspay_sessions"][saspay_payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }

    settings.PAYMENT_PROVIDER = "moneyfusion"
    seller_client(other).post(CHECKOUT, {"level": 1}, format="json")
    mf_payment = SubscriptionPayment.objects.get(provider="moneyfusion")
    both_providers["moneyfusion_tokens"][mf_payment.provider_reference] = {
        "status": "paid",
        "amount": mf_payment.amount_xof,
        "method": "wave",
    }

    call_command("reconcile_saspay_payments")

    saspay_payment.refresh_from_db()
    mf_payment.refresh_from_db()
    assert saspay_payment.status == "succeeded"
    assert mf_payment.status == "succeeded"
    out = capsys.readouterr().out
    assert "SasPay" in out and "MoneyFusion" in out


@pytest.mark.django_db
def test_the_seller_sync_reconciles_whichever_provider_the_payment_was_opened_with(
    settings, approved_seller, seller_client, both_providers
):
    """Synchronisation vendeur (retour de la page de paiement) : relit le paiement SasPay en
    attente même si MoneyFusion est maintenant le prestataire actif."""
    settings.PAYMENT_PROVIDER = "saspay"
    client = seller_client(approved_seller)
    client.post(CHECKOUT, {"level": 1}, format="json")
    payment = SubscriptionPayment.objects.get()
    both_providers["saspay_sessions"][payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }

    settings.PAYMENT_PROVIDER = "moneyfusion"
    assert client.post(SYNC).status_code == 204

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "active"


@pytest.mark.django_db
def test_reconcile_pending_payments_is_idempotent(
    settings, approved_seller, seller_client, both_providers
):
    """Appeler `reconcile_pending_payments` deux fois de suite (ex. la commande planifiée
    relancée 5 minutes plus tard) n'active ni ne clôture deux fois."""
    settings.PAYMENT_PROVIDER = "saspay"
    seller_client(approved_seller).post(CHECKOUT, {"level": 1}, format="json")
    payment = SubscriptionPayment.objects.get()
    both_providers["saspay_sessions"][payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }

    online.reconcile_pending_payments(approved_seller)
    online.reconcile_pending_payments(approved_seller)

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert Subscription.objects.filter(seller=approved_seller, status="active").count() == 1
