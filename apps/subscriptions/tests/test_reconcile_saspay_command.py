"""Commande `reconcile_saspay_payments` (DEC-133) : relit chez SasPay les paiements en
attente, à lancer périodiquement puisqu'aucun webhook SasPay n'est garanti d'arriver et que
SasPay ne redirige pas le navigateur après un échec. SasPay est simulé."""

import pytest
from django.core.management import call_command

from apps.integrations import saspay
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.online import SASPAY

CHECKOUT = "/api/v1/seller/subscriptions/checkout"


@pytest.fixture
def gateway(settings, monkeypatch):
    """SasPay simulé : une session créée par vendeur, état relu par session_status."""
    settings.PAYMENT_PROVIDER = "saspay"
    settings.SASPAY_API_KEY = "sk_test_cle"
    settings.SASPAY_WEBHOOK_SECRET = "secret-de-test"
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


def _checkout(seller_client, seller, level=2):
    return seller_client(seller).post(CHECKOUT, {"level": level}, format="json")


@pytest.mark.django_db
def test_a_successful_session_is_activated_by_the_command(
    approved_seller, seller_client, gateway, capsys
):
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "active"
    assert "activated : 1" in capsys.readouterr().out


@pytest.mark.django_db
def test_a_session_status_failed_is_not_terminal_and_stays_pending(
    approved_seller, seller_client, gateway
):
    """Constaté en production le 12/12/2026 : la page SasPay propose « Réessayer » sur la même
    session même quand l'API renvoie `status: FAILED`. Clôturer ici prendrait le risque de
    prendre l'argent d'un paiement réussi ensuite sur cette session sans jamais rien activer
    (`reconcile_saspay` ne relit que les paiements PENDING). Le paiement reste `pending`."""
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "FAILED",
        "transaction_status": "FAILED",
    }

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "pending"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "pending"


@pytest.mark.django_db
def test_a_failed_transaction_status_alone_is_not_terminal_and_stays_pending(
    approved_seller, seller_client, gateway
):
    """Seul `status` (la SESSION) clôture, jamais `transaction_status` seul : une session
    encore PENDING avec `transaction_status: FAILED` (une tentative ratée, mais la page reste
    ouverte pour réessayer) ne doit pas clôturer le paiement."""
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "PENDING",
        "transaction_status": "FAILED",
    }

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "pending"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "pending"


@pytest.mark.django_db
def test_a_session_left_pending_after_a_failed_attempt_can_still_be_paid_and_activated(
    approved_seller, seller_client, gateway
):
    """Suite logique des deux tests précédents : le vendeur réessaie sur la même session
    (toujours proposée par SasPay après un FAILED) et paie — la commande doit encore pouvoir
    l'activer, preuve qu'on n'a rien clôturé trop tôt."""
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "FAILED",
        "transaction_status": "FAILED",
    }
    call_command("reconcile_saspay_payments")
    payment.refresh_from_db()
    assert payment.status == "pending"  # pas clôturé

    gateway["sessions"][payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }
    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "active"


@pytest.mark.django_db
def test_an_expired_session_closes_the_payment_and_cancels_the_request(
    approved_seller, seller_client, gateway, capsys
):
    """EXPIRED (comme CANCELLED), à la différence de FAILED, est un état de session terminal :
    SasPay ne propose plus de la payer, la clôture est donc sûre."""
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "EXPIRED",
        "transaction_status": "FAILED",
    }

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "failed"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "cancelled"
    assert "failed : 1" in capsys.readouterr().out


@pytest.mark.django_db
def test_a_still_pending_session_is_left_untouched(approved_seller, seller_client, gateway):
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "pending"
    assert Subscription.objects.get(pk=payment.subscription_id).status == "pending"


@pytest.mark.django_db
def test_an_unreachable_saspay_leaves_the_payment_untouched(
    approved_seller, seller_client, gateway, monkeypatch, capsys
):
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()

    def unreachable(session_id):
        raise saspay.SaspayUnavailableError("SasPay est injoignable pour le moment.")

    monkeypatch.setattr(saspay, "session_status", unreachable)

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "pending"
    assert "unreachable : 1" in capsys.readouterr().out


@pytest.mark.django_db
def test_with_bictorys_as_the_active_provider_but_saspay_still_configured_it_is_still_read(
    settings, approved_seller, seller_client, gateway, capsys
):
    """Correction du 14/12/2026 : la commande relit tout prestataire configuré, pas seulement
    celui actif — un paiement SasPay en attente laissé par un ancien `PAYMENT_PROVIDER` doit
    pouvoir se clôturer ou s'activer même après le passage à bictorys (ou MoneyFusion)."""
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }
    settings.PAYMENT_PROVIDER = "bictorys"  # changé après le paiement SasPay en attente

    call_command("reconcile_saspay_payments")

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert "activated : 1" in capsys.readouterr().out


@pytest.mark.django_db
def test_when_saspay_is_not_configured_the_command_does_nothing(settings, capsys):
    settings.PAYMENT_PROVIDER = "saspay"
    settings.SASPAY_API_KEY = ""

    call_command("reconcile_saspay_payments")

    assert "pas configuré" in capsys.readouterr().out


@pytest.mark.django_db
def test_rerunning_the_command_does_not_activate_twice(approved_seller, seller_client, gateway):
    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    gateway["sessions"][payment.provider_reference] = {
        "status": "PAID",
        "transaction_status": "SUCCESS",
    }

    call_command("reconcile_saspay_payments")
    call_command("reconcile_saspay_payments")  # SasPay toujours payé, relancé 5 min plus tard

    assert Subscription.objects.filter(seller=approved_seller, status="active").count() == 1


@pytest.mark.django_db
def test_close_does_not_override_a_payment_already_succeeded(
    approved_seller, subscribe, seller_client, gateway
):
    """Ne teste pas une vraie concurrence (pas de threads) : prouve seulement que, appelé
    après coup sur un paiement déjà activé par `_activate` (ex. webhook ou relecture passés
    entre-temps), `_close` ne l'écrase jamais — grâce à son UPDATE conditionnel atomique
    (`WHERE status = pending`), qui ne touche plus aucune ligne une fois le paiement réussi."""
    from apps.subscriptions import online

    _checkout(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()
    reference = payment.provider_reference

    assert online._activate(reference, provider=SASPAY, method="") == "activated"
    payment.refresh_from_db()
    assert payment.status == "succeeded"
    subscription_id = payment.subscription_id

    closed = online._close(reference, failed=True, provider=SASPAY)

    assert closed is False  # déjà traité : rien à clôturer
    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert Subscription.objects.get(pk=subscription_id).status == "active"
