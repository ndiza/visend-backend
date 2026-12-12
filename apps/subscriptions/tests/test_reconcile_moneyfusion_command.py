"""Commande `reconcile_saspay_payments` (DEC-133/DEC-169) avec MoneyFusion comme prestataire
actif : elle doit relire chez MoneyFusion, pas chez SasPay. MoneyFusion est simulé."""

import pytest
from django.core.management import call_command

from apps.integrations import moneyfusion
from apps.subscriptions.models import Subscription, SubscriptionPayment

CHECKOUT = "/api/v1/seller/subscriptions/checkout"


@pytest.fixture
def gateway(settings, monkeypatch):
    settings.PAYMENT_PROVIDER = "moneyfusion"
    settings.MONEYFUSION_API_URL = "https://pay.moneyfusion.net/api/v1/marchand-test/money"
    state = {"tokens": {}, "created": []}

    def fake_create(**kwargs):
        token = f"token-{len(state['created']) + 1}"
        state["created"].append(kwargs)
        state["tokens"][token] = {"status": "pending", "amount": None, "method": ""}
        return {"link": f"https://pay.moneyfusion.net/{token}", "token": token}

    def fake_status(token):
        return state["tokens"][token]

    monkeypatch.setattr(moneyfusion, "create_checkout", fake_create)
    monkeypatch.setattr(moneyfusion, "payment_status", fake_status)
    return state


def _checkout(seller_client, seller, level=2):
    return seller_client(seller).post(CHECKOUT, {"level": level}, format="json")


@pytest.mark.django_db
def test_a_successful_payment_is_activated_by_the_command_with_moneyfusion_active(
    approved_seller, seller_client, gateway, capsys
):
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["tokens"][payment.provider_reference] = {
        "status": "paid",
        "amount": payment.amount_xof,
        "method": "wave",
    }

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "active"
    assert "activated : 1" in capsys.readouterr().out


@pytest.mark.django_db
def test_when_moneyfusion_is_not_configured_the_command_does_nothing(settings, capsys):
    settings.PAYMENT_PROVIDER = "moneyfusion"
    settings.MONEYFUSION_API_URL = ""

    call_command("reconcile_saspay_payments")

    assert "MoneyFusion n'est pas configuré" in capsys.readouterr().out


@pytest.mark.django_db
def test_an_unreachable_moneyfusion_leaves_the_payment_untouched(
    approved_seller, seller_client, gateway, monkeypatch, capsys
):
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()

    def unreachable(token):
        raise moneyfusion.MoneyfusionUnavailableError("MoneyFusion est injoignable.")

    monkeypatch.setattr(moneyfusion, "payment_status", unreachable)

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "pending"
    assert "unreachable : 1" in capsys.readouterr().out
