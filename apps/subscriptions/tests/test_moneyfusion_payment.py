"""Paiement en ligne des abonnements par MoneyFusion (DEC-169). MoneyFusion est simulé.

Documentation publique docs.moneyfusion.net/fr/webapi, lue le 12/12/2026 — jamais vérifiée en
conditions réelles. L'avis (webhook) n'est pas signé : seul le `tokenPay` sert de signal, l'état
est toujours relu chez MoneyFusion avant toute activation (voir `apps.subscriptions.online`)."""

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import SellerProfile
from apps.audit.models import AuditEvent
from apps.integrations import moneyfusion
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.selectors import catalog_access_for

CHECKOUT = "/api/v1/seller/subscriptions/checkout"
SYNC = "/api/v1/seller/subscriptions/sync"
WEBHOOK = "/api/v1/webhooks/moneyfusion"


@pytest.fixture
def gateway(settings, monkeypatch):
    """MoneyFusion simulé : pages de paiement créées et état renvoyé par payment_status."""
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


def _event(token="token-1", event="payin.session.completed"):  # noqa: S107 (jeton de test)
    return {"event": event, "tokenPay": token}


# --- Adaptateur (sans base de données)


def test_dec169_the_api_url_must_be_https(settings):
    settings.MONEYFUSION_API_URL = "http://pay.moneyfusion.net/api/v1/marchand/money"

    with pytest.raises(moneyfusion.MoneyfusionUnavailableError, match="HTTPS"):
        moneyfusion.create_checkout(
            amount_xof=1000,
            reference="ref-1",
            return_url="https://app/ok",
            webhook_url="https://app/webhooks/moneyfusion",
            customer={"name": "A", "phone": "770000000"},
            description="Test",
        )


def test_dec169_the_secret_api_url_is_never_logged_on_an_http_error(settings, monkeypatch, caplog):
    settings.MONEYFUSION_API_URL = "https://pay.moneyfusion.net/api/v1/marchand-secret-xyz/money"

    import urllib.error

    def fake_urlopen(request, timeout=20):
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with caplog.at_level("WARNING"), pytest.raises(moneyfusion.MoneyfusionUnavailableError):
        moneyfusion.create_checkout(
            amount_xof=1000,
            reference="ref-1",
            return_url="https://app/ok",
            webhook_url="https://app/webhooks/moneyfusion",
            customer={"name": "A", "phone": "770000000"},
            description="Test",
        )
    assert "marchand-secret-xyz" not in caplog.text


def test_dec169_status_reads_the_real_production_response(monkeypatch):
    """Réponse réelle de paiementNotif du 14/12/2026 (champs non sensibles conservés)."""
    import io
    import json

    body = {
        "statut": True,
        "data": {
            "statut": "paid",
            "Montant": 9603,
            "frais": 297,
            "moyen": "wave-senegal",
            "tokenPay": "tok",
        },
    }

    def fake_urlopen(request, timeout=20):
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    state = moneyfusion.payment_status("tok")
    assert state["status"] == "paid"
    assert state["amount"] == 9603
    assert state["fees"] == 297
    assert state["method"] == "wave-senegal"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (14900, 14900),
        ("14900", 14900),
        ("14900.0", 14900),
        (14900.0, 14900),
        ("14900.50", None),
        (14900.5, None),
        (None, None),
        ("", None),
        ("abc", None),
        (True, None),
    ],
)
def test_dec169_amounts_are_parsed_defensively_never_as_floats(value, expected):
    assert moneyfusion.parse_amount_xof(value) == expected


# --- DEC-178 : frais MoneyFusion ajoutés au moment du paiement


def test_dec178_the_fee_is_added_and_rounded_up_to_the_next_franc(settings):
    """Exemple confirmé (DEC-178) : 9 900 F → total 10 207 F, frais 307 F."""
    settings.MONEYFUSION_FEE_BASIS_POINTS = 300
    assert moneyfusion.total_with_fee_xof(9_900) == 10_207
    assert moneyfusion.fee_xof(9_900) == 307


def test_dec178_a_zero_rate_means_no_fee(settings):
    settings.MONEYFUSION_FEE_BASIS_POINTS = 0
    assert moneyfusion.total_with_fee_xof(9_900) == 9_900
    assert moneyfusion.fee_xof(9_900) == 0


def test_dec178_the_max_allowed_rate_of_2000_still_works(settings):
    settings.MONEYFUSION_FEE_BASIS_POINTS = 2_000  # 20 %, borne haute autorisée
    assert moneyfusion.total_with_fee_xof(8_000) == 10_000


@pytest.mark.parametrize("rate", [-1, 2_001, 10_000])
def test_dec178_a_rate_outside_0_2000_is_never_applied_silently(settings, rate):
    """Relecture : un taux mal réglé (ex. un pourcentage entré au lieu de points de base,
    ou 10 000 pour « 100 % ») ne doit jamais retomber en silence sur un montant sans frais —
    échec explicite (le contrôle système ``visend.E001`` est censé bloquer le démarrage avant
    d'en arriver là, voir ``test_moneyfusion_fee_check.py``)."""
    settings.MONEYFUSION_FEE_BASIS_POINTS = rate

    with pytest.raises(ValueError, match="MONEYFUSION_FEE_BASIS_POINTS"):
        moneyfusion.total_with_fee_xof(9_900)


# --- Parcours complet


@pytest.mark.django_db
def test_dec169_pay_with_moneyfusion_then_the_notice_rereads_and_activates(
    approved_seller, seller_client, gateway
):
    response = seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    assert response.status_code == 201
    assert response.json()["checkout_url"] == "https://pay.moneyfusion.net/token-1"
    # DEC-178 : le total (montant dû + frais) est envoyé à MoneyFusion, pas le montant dû seul.
    assert gateway["created"][0]["amount_xof"] == moneyfusion.total_with_fee_xof(14_900)
    assert gateway["created"][0]["return_url"].endswith("/app/abonnement?paiement=ok")
    payment = SubscriptionPayment.objects.get()
    assert (payment.provider, payment.provider_reference) == ("moneyfusion", "token-1")
    assert payment.amount_xof == 14_900  # montant dû, inchangé : sert à la période et au contrôle
    assert payment.total_xof == moneyfusion.total_with_fee_xof(14_900)
    assert payment.fee_xof == payment.total_xof - payment.amount_xof

    gateway["tokens"]["token-1"] = {"status": "paid", "amount": 14_900, "method": "wave"}
    response = APIClient().post(WEBHOOK, _event(), format="json")

    assert response.status_code == 200
    access = catalog_access_for(approved_seller)
    assert (access.subscription_state, access.level) == ("active", 2)
    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert AuditEvent.objects.filter(action="subscription.paid_online").exists()


@pytest.mark.django_db
def test_dec169_a_completed_notice_but_still_pending_on_reread_changes_nothing(
    approved_seller, seller_client, gateway
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    # L'avis dit « completed », mais la relecture chez MoneyFusion dit encore « pending ».
    response = APIClient().post(WEBHOOK, _event(), format="json")

    assert response.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"
    assert catalog_access_for(approved_seller).subscription_state == "none"


@pytest.mark.django_db
def test_dec169_a_different_amount_on_reread_is_never_activated(
    approved_seller, seller_client, gateway
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["tokens"]["token-1"] = {"status": "paid", "amount": 1, "method": "wave"}

    response = APIClient().post(WEBHOOK, _event(), format="json")

    assert response.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"
    assert catalog_access_for(approved_seller).subscription_state == "none"


@pytest.mark.django_db
def test_dec178_a_legacy_payment_without_a_recorded_total_keeps_the_old_control(
    approved_seller, seller_client, gateway
):
    """DEC-178 : un paiement MoneyFusion créé avant ce changement (``total_xof`` jamais
    renseigné) garde l'ancien contrôle. Cas réel du 14/12/2026 : Wave débite 9 900, MoneyFusion
    renvoie Montant 9 603 et frais 297 — les frais étaient retenus sur le prix envoyé tel quel,
    le payeur avait bien réglé le prix complet : l'abonnement est activé."""
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    payment = SubscriptionPayment.objects.get()
    price = payment.amount_xof
    payment.total_xof = None
    payment.fee_xof = None
    payment.save(update_fields=["total_xof", "fee_xof"])
    gateway["tokens"]["token-1"] = {
        "status": "paid",
        "amount": price - 297,
        "fees": 297,
        "method": "wave-senegal",
    }

    APIClient().post(WEBHOOK, _event(), format="json")

    assert SubscriptionPayment.objects.get().status == "succeeded"
    assert catalog_access_for(approved_seller).subscription_state == "active"


@pytest.mark.django_db
def test_dec178_the_merchant_amount_plus_fee_equal_to_the_sent_total_is_activated(
    approved_seller, seller_client, gateway, admin_user
):
    """Depuis DEC-178, le total envoyé à MoneyFusion couvre les frais : si MoneyFusion en
    retient malgré tout sur ce qu'il reverse, c'est au total envoyé qu'il faut comparer
    Montant + frais (pas au seul montant dû). I2 : le marchand reçoit alors quand même moins
    que le montant dû — accepté, mais journalisé et signalé à l'admin (le taux réglé est
    probablement trop bas)."""
    from django.core import mail

    admin_user.email = "admin@example.com"
    admin_user.save()
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    payment = SubscriptionPayment.objects.get()
    amount = payment.amount_xof - 50  # sous le montant dû
    fees = payment.total_xof - amount
    gateway["tokens"]["token-1"] = {
        "status": "paid",
        "amount": amount,
        "fees": fees,
        "method": "wave",
    }

    APIClient().post(WEBHOOK, _event(), format="json")

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert catalog_access_for(approved_seller).subscription_state == "active"
    event = AuditEvent.objects.get(action="subscription.moneyfusion_fee_rate_too_low")
    assert event.after == {
        "amount_due_xof": payment.amount_xof,
        "amount_received_xof": amount,
        "fee_xof": fees,
        "total_xof": payment.total_xof,
    }
    admin_mail = next(m for m in mail.outbox if m.to == ["admin@example.com"])
    assert "MONEYFUSION_FEE_BASIS_POINTS" in admin_mail.body
    assert str(amount) in admin_mail.body
    assert str(payment.amount_xof) in admin_mail.body


@pytest.mark.django_db
def test_dec178_an_amount_that_does_not_reach_the_sent_total_is_refused(
    approved_seller, seller_client, gateway
):
    """Montant 9 603 avec des frais qui ne couvrent que le montant dû (9 900), pas le total
    envoyé (avec les frais DEC-178) : refusé (filet de sécurité existant)."""
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    payment = SubscriptionPayment.objects.get()
    amount = payment.amount_xof - 297
    gateway["tokens"]["token-1"] = {
        "status": "paid",
        "amount": amount,
        "fees": 297,
        "method": "wave",
    }

    APIClient().post(WEBHOOK, _event(), format="json")

    assert SubscriptionPayment.objects.get().status == "pending"
    assert catalog_access_for(approved_seller).subscription_state == "none"


@pytest.mark.django_db
@pytest.mark.parametrize("amount, fees", [(9_000, 297), (9_000, None), (9_603, -1)])
def test_dec169_less_than_the_price_is_never_activated(
    approved_seller, seller_client, gateway, amount, fees
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["tokens"]["token-1"] = {
        "status": "paid",
        "amount": amount,
        "fees": fees,
        "method": "wave",
    }

    APIClient().post(WEBHOOK, _event(), format="json")

    assert SubscriptionPayment.objects.get().status == "pending"
    assert catalog_access_for(approved_seller).subscription_state == "none"


@pytest.mark.django_db
def test_dec169_a_forged_or_unknown_notice_has_no_effect(approved_seller, seller_client, gateway):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["tokens"]["token-1"] = {"status": "paid", "amount": 14_900, "method": "wave"}

    # Jeton inconnu : jamais relu chez MoneyFusion, aucun effet.
    response = APIClient().post(WEBHOOK, _event(token="jeton-invente"), format="json")
    assert response.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"

    # Événement non documenté : ignoré, aucun effet, même si le jeton est le bon.
    response = APIClient().post(
        WEBHOOK, {"event": "webhook.inconnu", "tokenPay": "token-1"}, format="json"
    )
    assert response.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"


@pytest.mark.django_db
def test_dec169_a_replayed_notice_has_no_effect(approved_seller, seller_client, gateway):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["tokens"]["token-1"] = {"status": "paid", "amount": 14_900, "method": "wave"}

    APIClient().post(WEBHOOK, _event(), format="json")
    APIClient().post(WEBHOOK, _event(), format="json")  # rejoué : aucun second effet

    assert Subscription.objects.filter(status="active").count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["failure", "no paid"])
def test_dec169_a_failure_or_no_paid_status_is_never_closed_automatically(
    approved_seller, seller_client, gateway, status
):
    """Leçon SasPay (12/12/2026) : un paiement que le client peut encore régler n'est jamais
    clôturé ; la documentation ne dit pas si `failure`/`no paid` sont définitifs."""
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    gateway["tokens"]["token-1"] = {"status": status, "amount": None, "method": ""}

    APIClient().post(WEBHOOK, _event(event="payin.session.cancelled"), format="json")

    assert SubscriptionPayment.objects.get().status == "pending"
    assert Subscription.objects.get().status == "pending"


@pytest.mark.django_db
def test_dec169_a_payment_that_failed_then_succeeds_is_still_activated(
    approved_seller, seller_client, gateway
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    payment = SubscriptionPayment.objects.get()
    gateway["tokens"]["token-1"] = {"status": "failure", "amount": None, "method": ""}
    APIClient().post(WEBHOOK, _event(event="payin.session.cancelled"), format="json")

    gateway["tokens"]["token-1"] = {
        "status": "paid",
        "amount": payment.amount_xof,
        "method": "wave",
    }
    APIClient().post(WEBHOOK, _event(event="payin.session.completed"), format="json")

    assert SubscriptionPayment.objects.get().status == "succeeded"
    assert Subscription.objects.get().status == "active"


@pytest.mark.django_db
def test_dec169_a_pending_status_is_left_untouched(approved_seller, seller_client, gateway):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    APIClient().post(WEBHOOK, _event(event="payin.session.pending"), format="json")

    assert SubscriptionPayment.objects.get().status == "pending"
    assert Subscription.objects.get().status == "pending"


@pytest.mark.django_db
def test_dec169_an_unreachable_moneyfusion_leaves_the_payment_untouched(
    approved_seller, seller_client, gateway, monkeypatch
):
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    def unreachable(token):
        raise moneyfusion.MoneyfusionUnavailableError("MoneyFusion est injoignable.")

    monkeypatch.setattr(moneyfusion, "payment_status", unreachable)

    response = APIClient().post(WEBHOOK, _event(), format="json")

    assert response.status_code == 200
    assert SubscriptionPayment.objects.get().status == "pending"


@pytest.mark.django_db
def test_dec169_back_from_checkout_the_seller_sync_reads_only_their_payments(
    approved_seller, seller_client, gateway, make_seller, admin_user
):
    other = make_seller(phone="+221770000099")
    from django.utils import timezone

    other.status = SellerProfile.Status.APPROVED
    other.reviewed_by, other.reviewed_at = admin_user, timezone.now()
    other.save()
    seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")
    seller_client(other).post(CHECKOUT, {"level": 1}, format="json")
    gateway["tokens"]["token-1"] = {"status": "paid", "amount": 14_900, "method": "wave"}
    gateway["tokens"]["token-2"] = {"status": "paid", "amount": 9_900, "method": "wave"}

    assert seller_client(approved_seller).post(SYNC).status_code == 204

    assert catalog_access_for(approved_seller).subscription_state == "active"
    other_payment = SubscriptionPayment.objects.get(provider_reference="token-2")
    assert other_payment.status == "pending"  # l'autre vendeur n'est pas touché


@pytest.mark.django_db
def test_dec169_an_upgrade_through_moneyfusion_charges_the_prorata(
    approved_seller, seller_client, gateway, subscribe
):
    subscribe(approved_seller, 2)

    seller_client(approved_seller).post(CHECKOUT, {"level": 3}, format="json")

    payment = SubscriptionPayment.objects.get()
    assert 0 < payment.amount_xof < 5_000  # DEC-130 : différence au prorata, montant dû
    # DEC-178 : les frais s'appliquent aussi à une montée au prorata, sur cette différence.
    assert gateway["created"][0]["amount_xof"] == moneyfusion.total_with_fee_xof(payment.amount_xof)
    assert payment.fee_xof == gateway["created"][0]["amount_xof"] - payment.amount_xof


@pytest.mark.django_db
def test_dec178_the_manual_review_email_shows_what_was_actually_paid_fee_included(
    approved_seller, admin_user
):
    """DEC-178 : l'e-mail « Paiement à régulariser » (I1) affiche le total réellement payé
    (montant dû + frais), pas seulement le montant dû — sinon l'admin sous-estime ce qu'il y a
    à rembourser."""
    from django.core import mail

    from apps.subscriptions import online
    from apps.subscriptions.models import Subscription, SubscriptionPlan

    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    admin_user.email = "admin@example.com"
    admin_user.save()
    plan = SubscriptionPlan.objects.get(level=1)
    subscription = Subscription.objects.create(
        seller=approved_seller, plan=plan, price_xof=9_900, status=Subscription.Status.PENDING
    )
    payment = SubscriptionPayment.objects.create(
        subscription=subscription,
        provider=online.MONEYFUSION,
        provider_reference="ref-dec178",
        amount_xof=9_900,
        fee_xof=307,
        total_xof=10_207,
    )

    online._notify_payment_needs_manual_review(
        approved_seller, payment, subscription, "exemple de test"
    )

    admin_mail = next(m for m in mail.outbox if m.to == ["admin@example.com"])
    assert "10207" in admin_mail.body.replace(" ", "").replace(" ", "")
    assert "307" in admin_mail.body
    assert "frais de paiement" in admin_mail.body.lower()


@pytest.mark.django_db
def test_dec169_without_moneyfusion_configured_online_payment_is_off(
    approved_seller, seller_client, settings
):
    settings.PAYMENT_PROVIDER = "moneyfusion"
    settings.MONEYFUSION_API_URL = ""

    access = seller_client(approved_seller).get("/api/v1/seller/access").json()
    response = seller_client(approved_seller).post(CHECKOUT, {"level": 2}, format="json")

    assert access["online_payment"] is False
    assert response.status_code == 503
