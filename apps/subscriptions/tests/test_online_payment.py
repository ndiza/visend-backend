"""Paiement en ligne des abonnements par Bictorys (DEC-124). Bictorys est simulé."""

import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.core.working_time import add_months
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
    # DEC-178 : Bictorys n'a jamais de frais dans le code.
    assert (payment.fee_xof, payment.total_xof) == (None, None)
    assert catalog_access_for(approved_seller).subscription_state == "none"  # pas encore payé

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
def test_B1_an_online_renewal_during_grace_starts_on_payment_day_not_the_lapsed_due_date(
    approved_seller, subscribe, seller_client, online
):
    """B1 (relecture 2/3) : la grâce ne compte comme période en cours que pour l'admin
    (``after_current``). En ligne, pendant la grâce, un renouvellement démarre le jour du
    paiement, comme s'il n'y avait pas de période en cours (comportement d'origine)."""
    from datetime import timedelta

    now = timezone.now()
    subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=32), ends_at=now - timedelta(days=2)
    )

    _start(seller_client, approved_seller, level=2)
    reference = SubscriptionPayment.objects.get(provider="bictorys").provider_reference

    _notify(_paid(reference))

    renewed = Subscription.objects.get(payments__provider_reference=reference)
    assert renewed.starts_at > now - timedelta(minutes=1)  # aujourd'hui, pas l'échéance passée


@pytest.mark.django_db
def test_L2_B_07_online_upgrade_confirmed_by_webhook_pays_only_the_prorated_difference(
    approved_seller, subscribe, seller_client, online
):
    """DEC-168 (reprend DEC-130) : une montée en ligne paie seulement la différence de prix au
    prorata du temps restant, démarre tout de suite, dure jusqu'à la même échéance (celle de
    l'ancien niveau, jamais remplacée par une nouvelle échéance pleine) et absorbe l'ancien
    niveau sans perte."""
    from apps.subscriptions.models import SubscriptionPlan
    from apps.subscriptions.periods import quote
    from apps.subscriptions.selectors import catalog_access_for

    current = subscribe(approved_seller, 1)
    offer = quote(approved_seller, SubscriptionPlan.objects.get(level=3), timezone.now())

    _start(seller_client, approved_seller, level=3)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert payment.amount_xof == offer.amount_due_xof  # jamais le prix plein du niveau 3
    assert payment.amount_xof > 0

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof, event="evt-upgrade"))

    upgraded = payment.subscription
    upgraded.refresh_from_db()
    assert upgraded.status == "active"
    assert upgraded.ends_at == current.ends_at  # même échéance, pas un mois plein depuis l'avis
    current.refresh_from_db()
    assert current.status == "replaced"  # absorbée, pas perdue : même durée au nouveau niveau
    assert catalog_access_for(approved_seller).level == 3


@pytest.mark.django_db
def test_L2_B_08_the_amount_sent_to_the_provider_is_the_prorated_difference_never_the_full_price(
    approved_seller, subscribe, seller_client, online
):
    from apps.subscriptions.models import SubscriptionPlan

    subscribe(
        approved_seller,
        1,
        starts_at=timezone.now() - timedelta(days=15),
        ends_at=timezone.now() + timedelta(days=15),
    )

    _start(seller_client, approved_seller, level=3)

    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert payment.amount_xof < SubscriptionPlan.objects.get(level=3).price_xof
    assert payment.amount_xof > 0


@pytest.mark.django_db
def test_L2_B_14_a_replayed_notification_does_not_activate_twice(
    approved_seller, seller_client, online
):
    _start(seller_client, approved_seller)
    payment = SubscriptionPayment.objects.get()

    _notify(_paid(payment.provider_reference, event="evt-dup"))
    _notify(_paid(payment.provider_reference, event="evt-dup"))  # même avis, rejoué

    assert Subscription.objects.filter(status="active").count() == 1


@pytest.mark.django_db
def test_L2_B_15_a_pending_payment_with_a_legacy_ends_at_is_still_activated(
    approved_seller, subscribe, seller_client, online
):
    """H-16 : un paiement « en attente » créé avant la mise en ligne de ce lot, avec `ends_at`
    déjà fixé selon l'ancienne règle DEC-130, est activé selon les termes acceptés au paiement
    (branche historique transitoire, pas une régression)."""
    current = subscribe(approved_seller, 1)
    _start(seller_client, approved_seller, level=3)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    # Simule une demande créée sous l'ancienne règle : échéance déjà fixée à l'ancienne.
    Subscription.objects.filter(pk=payment.subscription_id).update(ends_at=current.ends_at)

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof, event="evt-legacy"))

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    upgraded = payment.subscription
    upgraded.refresh_from_db()
    assert upgraded.ends_at == current.ends_at  # activé selon les termes acceptés au paiement


@pytest.mark.django_db
def test_B1_a_stale_renewal_quote_does_not_erase_a_meanwhile_confirmed_upgrade(
    approved_seller, subscribe, seller_client, admin_user, online
):
    """B1 (relecture) : le vendeur ouvre un lien de renouvellement au niveau 2 (devis
    ``renew``) ; avant de payer, une montée au niveau 3 est confirmée par un autre biais
    (admin). Le paiement du premier lien arrive ensuite : le calcul à jour voudrait
    remplacer la période niveau 3 (devenu une « descente » vers le niveau 2), ce que le
    devis d'origine n'annonçait pas. Rien n'est remplacé ; l'argent est pris, la demande
    annulée, l'admin prévenu."""
    import re

    from django.core import mail

    from apps.subscriptions.services import activate_subscription

    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    admin_user.email = "admin@example.com"
    admin_user.save()
    subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=2)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    pending = payment.subscription
    assert pending.quoted_kind == "renew"
    assert pending.quoted_current_level == 2

    # DEC-166 (choix C) bloque désormais ce croisement à l'admin. Le cas reste possible pour un
    # paiement ouvert avant la mise en ligne de DEC-166 : on contourne le blocage pour vérifier
    # que le filet de sécurité B1 tient toujours.
    from unittest import mock

    with mock.patch("apps.subscriptions.services.has_pending_payment", return_value=False):
        upgraded = activate_subscription(
            approved_seller,
            admin=admin_user,
            level=3,
            months=1,
            start="upgrade",
            method="wave",
            reference="WV-MEANTIME",
        )

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof, event="evt-stale"))

    payment.refresh_from_db()
    pending.refresh_from_db()
    upgraded.refresh_from_db()
    assert payment.status == "succeeded"  # l'argent est pris
    assert pending.status == "cancelled"  # rien n'est activé à sa place
    assert upgraded.status == "active"  # la montée au niveau 3 n'est jamais perdue
    assert AuditEvent.objects.filter(action="subscription.quote_stale_cancelled").exists()
    assert catalog_access_for(approved_seller).level == 3
    # I1 (relecture 2/3) : l'argent pris sans activation prévient réellement quelqu'un.
    assert len(mail.outbox) == 2
    admin_mail = next(m for m in mail.outbox if m.to == ["admin@example.com"])
    seller_mail = next(m for m in mail.outbox if m.to == ["awa@example.com"])
    assert str(payment.amount_xof) in admin_mail.body
    assert payment.provider_reference in admin_mail.body
    assert "régulariser" in admin_mail.body.lower()
    assert str(payment.amount_xof) in seller_mail.body
    assert "reçu" in seller_mail.body.lower()
    assert not re.search(r"DEC-\d+|PD-\d+", seller_mail.body)


@pytest.mark.django_db
def test_I1_a_payment_cashed_too_late_notifies_admins_and_the_seller(
    approved_seller, subscribe, seller_client, online, admin_user
):
    """I1 (relecture 2/3) : paiement encaissé mais rien activé (branche historique H-16,
    payé après l'échéance visée). Même notification que pour un devis périmé."""
    import re

    from django.core import mail

    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    admin_user.email = "admin@example.com"
    admin_user.save()
    subscribe(approved_seller, 1)
    _start(seller_client, approved_seller, level=3)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    # Simule une demande créée sous l'ancienne règle, dont l'échéance visée est déjà passée.
    Subscription.objects.filter(pk=payment.subscription_id).update(
        ends_at=timezone.now() - timedelta(minutes=5)
    )

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof, event="evt-too-late"))

    payment.refresh_from_db()
    pending = payment.subscription
    pending.refresh_from_db()
    assert payment.status == "succeeded"  # l'argent est pris
    assert pending.status == "cancelled"
    assert AuditEvent.objects.filter(action="subscription.upgrade_paid_too_late").exists()
    assert len(mail.outbox) == 2
    admin_mail = next(m for m in mail.outbox if m.to == ["admin@example.com"])
    seller_mail = next(m for m in mail.outbox if m.to == ["awa@example.com"])
    assert str(payment.amount_xof) in admin_mail.body
    assert payment.provider_reference in admin_mail.body
    assert "régulariser" in admin_mail.body.lower()
    assert str(payment.amount_xof) in seller_mail.body
    assert "reçu" in seller_mail.body.lower()
    assert not re.search(r"DEC-\d+|PD-\d+", seller_mail.body)


@pytest.mark.django_db
def test_I1_an_email_failure_does_not_block_the_cancellation_already_decided(
    approved_seller, subscribe, seller_client, online, admin_user, monkeypatch
):
    """Un échec d'envoi ne doit jamais remettre en cause l'annulation déjà décidée (argent
    pris, abonnement annulé) ; il est seulement journalisé."""
    from apps.subscriptions import online as online_module

    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    admin_user.email = "admin@example.com"
    admin_user.save()
    monkeypatch.setattr(online_module, "send_action_email", lambda **kwargs: False)
    subscribe(approved_seller, 1)
    _start(seller_client, approved_seller, level=3)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    Subscription.objects.filter(pk=payment.subscription_id).update(
        ends_at=timezone.now() - timedelta(minutes=5)
    )

    outcome = _notify(_paid(payment.provider_reference, amount=payment.amount_xof))

    assert outcome.status_code == 200
    payment.refresh_from_db()
    assert payment.status == "succeeded"
    payment.subscription.refresh_from_db()
    assert payment.subscription.status == "cancelled"
    assert AuditEvent.objects.filter(action="subscription.manual_review_alert_failed").exists()


@pytest.mark.django_db
def test_without_keys_online_payment_is_unavailable(approved_seller, seller_client, settings):
    settings.BICTORYS_API_KEY = ""

    response = _start(seller_client, approved_seller)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "online_payment_unavailable"
    access = seller_client(approved_seller).get("/api/v1/seller/access").json()
    assert access["online_payment"] is False


# --- Relecture du 12/12 (bloquant 2) : non-régression, échéance passée entre devis et confirmation


@pytest.mark.django_db
def test_B2_12_12_a_renewal_confirmed_right_after_the_due_date_still_activates_a_month(
    approved_seller, subscribe, seller_client, online
):
    """Un renouvellement lancé juste avant l'échéance (devis « renew », prix plein) ne doit
    pas être annulé comme « devis périmé » simplement parce que l'échéance est dépassée entre
    le devis et la confirmation (ex. devis à 17 h 55, échéance à 18 h 00, confirmation à
    18 h 05) : le montant déjà payé (prix plein) reste valable pour activer un mois dès
    maintenant, comme un nouvel abonnement."""
    current = subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=2)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    pending = payment.subscription
    assert pending.quoted_kind == "renew"
    # Simule l'échéance dépassée entre le devis (ci-dessus) et la confirmation (ci-dessous).
    Subscription.objects.filter(pk=current.pk).update(ends_at=timezone.now() - timedelta(minutes=5))

    assert _notify(_paid(payment.provider_reference, amount=payment.amount_xof)).status_code == 200

    payment.refresh_from_db()
    pending.refresh_from_db()
    assert payment.status == "succeeded"
    assert pending.status == "active"  # activé, pas annulé
    assert pending.starts_at is not None
    assert pending.ends_at == add_months(pending.starts_at, 1)
    assert not AuditEvent.objects.filter(action="subscription.quote_stale_cancelled").exists()


# --- Relecture du 12/12 (bloquant 3) : filet élargi, pas d'extension gratuite -------------------


@pytest.mark.django_db
def test_B3_12_12_an_upgrade_quote_followed_by_a_scheduled_downgrade_is_not_underpaid(
    approved_seller, subscribe, seller_client, online, admin_user
):
    """Le vendeur demande une montée vers le Niveau 4 (devis calculé sur la seule période
    Niveau 3 en cours). Avant qu'il paie, l'admin programme une descente vers le Niveau 2 à la
    suite (après l'échéance du Niveau 3) : la montée doit désormais aussi couvrir cette
    période programmée, à un prix différent — le devis initial, moins cher, est désormais
    périmé (bloquant 3 : type inchangé mais montant dû supérieur à ce qui a été payé). Rien
    n'est activé gratuitement en plus de ce qui a été payé ; l'admin est prévenu."""
    from django.core import mail

    from apps.subscriptions.models import SubscriptionPlan
    from apps.subscriptions.services import activate_subscription

    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    admin_user.email = "admin@example.com"
    admin_user.save()
    subscribe(approved_seller, 3)

    assert _start(seller_client, approved_seller, level=4).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    pending = payment.subscription
    assert pending.quoted_kind == "upgrade"
    quoted_amount = payment.amount_xof
    assert 0 < quoted_amount < SubscriptionPlan.objects.get(level=4).price_xof

    # Pendant que le lien de paiement attend, l'admin programme une descente au Niveau 2.
    from unittest import mock

    with mock.patch("apps.subscriptions.services.has_pending_payment", return_value=False):
        activate_subscription(
            approved_seller,
            admin=admin_user,
            level=2,
            months=1,
            start="after_current",
            method="wave",
            reference="WV-DOWN-MEANTIME",
        )

    _notify(_paid(payment.provider_reference, amount=quoted_amount, event="evt-underpaid"))

    payment.refresh_from_db()
    pending.refresh_from_db()
    assert payment.status == "succeeded"  # l'argent est pris
    assert pending.status == "cancelled"  # rien activé à sa place : le devis sous-payait
    assert AuditEvent.objects.filter(action="subscription.quote_stale_cancelled").exists()
    assert len(mail.outbox) == 2
