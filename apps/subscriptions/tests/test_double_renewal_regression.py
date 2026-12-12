"""Plan de test B2 (double paiement d'abonnement) + I1 (rappel d'échéance), reproduction
explicite. Un vendeur qui renouvelle deux fois de suite (en ligne, ou l'admin « à la suite »)
doit obtenir deux périodes bout à bout, jamais deux périodes qui se recouvrent (H5).

Mécanisme observé par lecture du code : `selectors.last_paid_subscription` exige
`starts_at <= now`. Une période déjà payée mais qui commence dans le futur (ex. juste après
un premier renouvellement, le même jour) est donc ignorée, et le code retombe sur l'ancienne
période (déjà `EXPIRED`, mais encore repérée car son `ends_at` est dans le futur). `quote()` et
le webhook s'ancrent alors sur cette ancienne échéance au lieu de la nouvelle, ce qui recrée
exactement la même période une seconde fois.
"""

import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.working_time import add_months
from apps.integrations import bictorys
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.periods import quote
from apps.subscriptions.reminders import send_renewal_reminders
from apps.subscriptions.selectors import catalog_access_for
from apps.subscriptions.services import activate_subscription

CHECKOUT = "/api/v1/seller/subscriptions/checkout"
WEBHOOK = "/api/v1/webhooks/bictorys"
SECRET = "secret-de-test"


@pytest.fixture
def online(settings):
    settings.BICTORYS_API_KEY = "cle-de-test"
    settings.BICTORYS_WEBHOOK_SECRET = SECRET


@pytest.fixture(autouse=True)
def _fake_bictorys_checkout(monkeypatch):
    monkeypatch.setattr(
        bictorys,
        "create_checkout",
        lambda **kwargs: {"link": "https://pay.test/x", "charge_id": "c"},
    )


def _start(seller_client, seller, level=2):
    return seller_client(seller).post(CHECKOUT, {"level": level}, format="json")


def _notify(payload, *, secret=SECRET, hmac_mode=True):
    raw = json.dumps(payload).encode()
    if hmac_mode:
        ts = str(int(time.time() * 1000))
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
        headers = {"HTTP_X_WEBHOOK_SIGNATURE": sig, "HTTP_X_WEBHOOK_TIMESTAMP": ts}
    else:
        headers = {"HTTP_X_SECRET_KEY": secret}
    return APIClient().post(WEBHOOK, raw, content_type="application/json", **headers)


def _paid(reference, amount, event):
    return {
        "id": event,
        "status": "succeeded",
        "pspName": "wave_money",
        "amount": amount,
        "currency": "XOF",
        "paymentReference": reference,
        "timestamp": "2026-11-23 10:00:00.1",
    }


@pytest.mark.django_db
def test_B2_01_two_online_renewals_the_same_day_do_not_overlap(
    approved_seller, subscribe, seller_client, online
):
    current = subscribe(approved_seller, 2)  # actif, ~29 jours restants

    # 1er renouvellement, payé.
    _start(seller_client, approved_seller, level=2)
    payment1 = SubscriptionPayment.objects.order_by("id").last()
    _notify(_paid(payment1.provider_reference, payment1.amount_xof, "evt-1"))
    first_renewal = Subscription.objects.exclude(pk=current.pk).get(status="active")
    assert first_renewal.starts_at == current.ends_at

    # 2e renouvellement, le même jour, payé lui aussi.
    _start(seller_client, approved_seller, level=2)
    payment2 = SubscriptionPayment.objects.order_by("id").last()
    _notify(_paid(payment2.provider_reference, payment2.amount_xof, "evt-2"))

    periods = list(
        Subscription.objects.filter(seller=approved_seller, plan_id=2).order_by("starts_at")
    )
    starts = [p.starts_at for p in periods]
    ends = [p.ends_at for p in periods]
    assert len(set(zip(starts, ends, strict=True))) == len(periods), (
        "deux périodes identiques : le second paiement a recréé la même période que le premier"
    )
    second_renewal = Subscription.objects.filter(status="active").order_by("-ends_at").first()
    assert second_renewal.starts_at == first_renewal.ends_at  # bout à bout, jamais de recouvrement


@pytest.mark.django_db
def test_B2_02_quote_shows_the_real_start_after_an_already_paid_renewal(
    approved_seller, subscribe, seller_client, online
):
    current = subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=2)
    payment = SubscriptionPayment.objects.get()
    _notify(_paid(payment.provider_reference, payment.amount_xof, "evt-1"))
    first_renewal = Subscription.objects.exclude(pk=current.pk).get(status="active")

    offer = quote(approved_seller, first_renewal.plan, timezone.now())

    assert offer.starts_at == first_renewal.ends_at  # la vraie prochaine échéance
    assert offer.starts_at != current.ends_at  # pas l'ancienne échéance déjà payée


@pytest.mark.django_db
def test_B2_03_admin_after_current_anchors_on_the_latest_paid_period(
    approved_seller, subscribe, seller_client, online, admin_user
):
    current = subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=2)
    payment = SubscriptionPayment.objects.get()
    _notify(_paid(payment.provider_reference, payment.amount_xof, "evt-1"))
    first_renewal = Subscription.objects.exclude(pk=current.pk).get(status="active")

    second = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=2,
        months=1,
        start="after_current",
        method="wave",
        reference="WV-ADMIN-1",
    )

    assert second.starts_at == first_renewal.ends_at  # jamais l'ancienne échéance (current.ends_at)


@pytest.mark.django_db
def test_B2_04_two_admin_after_current_calls_chain_without_duplication(
    approved_seller, subscribe, admin_user
):
    current = subscribe(approved_seller, 2)

    first = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=2,
        months=1,
        start="after_current",
        method="wave",
        reference="WV-A",
    )
    second = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=2,
        months=1,
        start="after_current",
        method="wave",
        reference="WV-B",
    )

    assert first.starts_at == current.ends_at
    assert second.starts_at == first.ends_at
    assert (first.starts_at, first.ends_at) != (second.starts_at, second.ends_at)


@pytest.mark.django_db
def test_I1_01_no_renewal_reminder_once_the_next_period_is_already_paid(
    approved_seller, subscribe, admin_user
):
    """Lié à B2 : le rappel d'échéance ne doit plus être envoyé une fois le renouvellement
    suivant déjà payé, même si ce renouvellement commence dans le futur (même cause que B2)."""
    approved_seller.user.email = "vendeur@example.com"
    approved_seller.user.save()
    current = subscribe(approved_seller, 2)
    activate_subscription(
        approved_seller,
        admin=admin_user,
        level=2,
        months=1,
        start="after_current",
        method="wave",
        reference="WV-NEXT",
    )

    # Rappel lancé 2 jours avant l'échéance de la période actuelle (cas "soon"), déjà payée.
    sent = send_renewal_reminders(current.ends_at - timedelta(days=2))

    assert sent == 0
    assert mail.outbox == []


@pytest.mark.django_db
def test_B2_06_upgrade_then_renew_the_same_day_anchors_on_the_same_due_date(
    approved_seller, subscribe, admin_user
):
    """DEC-168 : une montée garde la même échéance que l'ancien niveau (prorata), elle n'en
    crée jamais une nouvelle. Un renouvellement le même jour au nouveau niveau doit s'ancrer
    sur cette échéance inchangée (régression de l'ancrage B2/H5 sous la nouvelle règle)."""
    current = subscribe(approved_seller, 1)

    upgraded = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=4,
        months=1,
        start="upgrade",
        method="wave",
        reference="WAVE-UP-1",
    )
    assert upgraded.ends_at == current.ends_at  # même échéance que l'ancien niveau, inchangée

    offer = quote(approved_seller, upgraded.plan, timezone.now())

    assert offer.starts_at == upgraded.ends_at
    assert offer.starts_at == current.ends_at


@pytest.mark.django_db
def test_B2_05_non_regression_single_renewal_still_starts_right_after_the_current_period(
    approved_seller, subscribe, seller_client, online
):
    current = subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=2)
    payment = SubscriptionPayment.objects.get()

    _notify(_paid(payment.provider_reference, payment.amount_xof, "evt-1"))

    renewed = Subscription.objects.exclude(pk=current.pk).get(status="active")
    assert renewed.starts_at == current.ends_at
    assert renewed.ends_at == add_months(current.ends_at, 1)
    assert catalog_access_for(approved_seller).level == 2


@pytest.mark.django_db
def test_DEC168_an_upgrade_absorbs_an_advance_period_at_the_same_old_level(
    approved_seller, subscribe, admin_user
):
    """DEC-168 (détail proposition) : un renouvellement payé en avance au même niveau
    (« after_current ») n'est pas perdu quand une montée est confirmée le même jour : les
    deux périodes de l'ancien niveau sont absorbées (`replaced`) dans une seule période au
    nouveau niveau, jusqu'à la même échéance que l'avance — jamais une échéance plus courte."""
    current = subscribe(approved_seller, 1)
    advance = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=1,
        months=1,
        start="after_current",
        method="wave",
        reference="WV-ADVANCE",
    )

    upgraded = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=4,
        months=1,
        start="upgrade",
        method="wave",
        reference="WV-UPGRADE",
    )

    current.refresh_from_db()
    advance.refresh_from_db()
    assert current.status == "replaced"
    assert advance.status == "replaced"
    assert upgraded.ends_at == advance.ends_at  # même échéance que l'avance, rien n'est perdu
    assert catalog_access_for(approved_seller, advance.ends_at - timedelta(seconds=1)).level == 4
    assert catalog_access_for(approved_seller, advance.ends_at + timedelta(days=1)).level == 4


@pytest.mark.django_db
def test_B2_07_quote_matches_the_period_and_amount_the_webhook_actually_activates(
    approved_seller, subscribe, seller_client, online
):
    """B2-07 (intégration) : le devis annoncé avant paiement (`quote`) correspond exactement à
    la période et au montant que le webhook active ensuite — pour le premier renouvellement et
    pour un second renouvellement le même jour (bout à bout, jamais de recouvrement)."""
    current = subscribe(approved_seller, 2)
    plan = current.plan

    offer_1 = quote(approved_seller, plan, timezone.now())
    _start(seller_client, approved_seller, level=2)
    payment_1 = SubscriptionPayment.objects.order_by("id").last()
    assert payment_1.amount_xof == offer_1.amount_due_xof

    _notify(_paid(payment_1.provider_reference, payment_1.amount_xof, "evt-b2-07-a"))
    first_renewal = Subscription.objects.exclude(pk=current.pk).get(status="active")
    assert (first_renewal.starts_at, first_renewal.ends_at) == (
        offer_1.starts_at,
        add_months(offer_1.starts_at, 1),
    )

    offer_2 = quote(approved_seller, plan, timezone.now())
    assert offer_2.starts_at == first_renewal.ends_at  # devis à jour : pas de recouvrement

    _start(seller_client, approved_seller, level=2)
    payment_2 = SubscriptionPayment.objects.order_by("id").last()
    assert payment_2.amount_xof == offer_2.amount_due_xof

    _notify(_paid(payment_2.provider_reference, payment_2.amount_xof, "evt-b2-07-b"))
    second_renewal = Subscription.objects.filter(status="active").order_by("-ends_at").first()
    assert (second_renewal.starts_at, second_renewal.ends_at) == (
        offer_2.starts_at,
        add_months(offer_2.starts_at, 1),
    )
