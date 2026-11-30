"""DEC-130 : changement de niveau en cours de période, comme les autres SaaS.

Montée : tout de suite, jusqu'à la même échéance, différence au prorata (franc supérieur).
Descente : à l'échéance, au prix plein. Prix : 9 900 / 14 900 / 19 900 / 24 900 F CFA.
"""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.proration import quote, upgrade_amount
from apps.subscriptions.selectors import catalog_access_for
from apps.subscriptions.services import activate_subscription
from apps.subscriptions.tests.test_online_payment import _notify, _paid, _start, online  # noqa: F401

OPTIONS = "/api/v1/seller/subscriptions/options"


# --- Calcul du prorata (entiers, sans base de données)


def test_dec130_half_of_a_30_day_month_costs_half_the_difference():
    now = datetime(2026, 11, 1, tzinfo=UTC)
    ends = datetime(2026, 11, 16, tzinfo=UTC)  # 15 jours sur 30
    assert upgrade_amount(5_000, now, ends) == 2_500


def test_dec130_a_full_month_left_costs_the_full_difference():
    now = datetime(2026, 11, 10, tzinfo=UTC)
    assert upgrade_amount(5_000, now, datetime(2026, 12, 10, tzinfo=UTC)) == 5_000


def test_dec130_the_amount_is_rounded_up_to_the_franc():
    now = datetime(2026, 11, 1, tzinfo=UTC)
    ends = datetime(2026, 11, 11, tzinfo=UTC)  # 10 jours sur 30 : 5 000 / 3 = 1 666,67
    amount = upgrade_amount(5_000, now, ends)
    assert amount == 1_667 and isinstance(amount, int)


def test_dec130_several_months_left_are_counted_month_by_month():
    # Abonnement de plusieurs mois activé par l'admin : 2 mois entiers + 15 jours sur 30.
    now = datetime(2026, 9, 1, tzinfo=UTC)
    ends = datetime(2026, 11, 16, tzinfo=UTC)  # 2 mois + 15 jours de novembre (30 jours)
    assert upgrade_amount(5_000, now, ends) == 5_000 * 2 + 2_500


def test_dec130_a_31_day_month_is_prorated_on_31_days():
    now = datetime(2027, 1, 1, tzinfo=UTC)
    ends = datetime(2027, 1, 16, tzinfo=UTC)  # 15 jours sur 31 : 2 419,35 → 2 420
    assert upgrade_amount(5_000, now, ends) == 2_420


def test_dec130_one_second_left_still_costs_at_least_one_franc():
    now = datetime(2026, 11, 1, tzinfo=UTC)
    assert upgrade_amount(5_000, now, now + timedelta(seconds=1)) == 1


# --- Devis par niveau


def _past_commitment(seller, subscribe):
    """DEC-138 : un premier mois payé il y a plus de 3 mois (la descente est alors possible)."""
    now = timezone.now()
    subscribe(
        seller,
        2,
        starts_at=now - timedelta(days=130),
        ends_at=now - timedelta(days=100),
        status="expired",
    )


@pytest.mark.django_db
def test_dec130_quotes_for_a_seller_at_level_2(approved_seller, subscribe):
    _past_commitment(approved_seller, subscribe)
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=15)
    )
    plans = {p.level: p for p in SubscriptionPlan.objects.all()}

    lower, same, higher = (quote(approved_seller, plans[lvl], now) for lvl in (1, 2, 3))

    assert (lower.kind, lower.amount_due_xof, lower.starts_at) == (
        "downgrade",
        9_900,
        current.ends_at,
    )
    assert (same.kind, same.amount_due_xof, same.starts_at) == ("renew", 14_900, current.ends_at)
    assert higher.kind == "upgrade"
    assert higher.starts_at is None and higher.ends_at == current.ends_at
    assert higher.amount_due_xof == upgrade_amount(5_000, now, current.ends_at)
    assert 0 < higher.amount_due_xof < 5_000


@pytest.mark.django_db
def test_dec130_without_a_live_subscription_every_level_is_a_full_month(approved_seller, subscribe):
    now = timezone.now()
    subscribe(
        approved_seller,
        2,
        starts_at=now - timedelta(days=40),
        ends_at=now - timedelta(days=10),
        status="expired",
    )

    offer = quote(approved_seller, SubscriptionPlan.objects.get(level=3), now)

    assert (offer.kind, offer.amount_due_xof) == ("new", 19_900)


@pytest.mark.django_db
def test_dec130_the_options_endpoint_lists_every_level(approved_seller, subscribe, seller_client):
    _past_commitment(approved_seller, subscribe)
    subscribe(approved_seller, 2)

    rows = seller_client(approved_seller).get(OPTIONS).json()

    assert [r["kind"] for r in rows] == ["downgrade", "renew", "upgrade", "upgrade"]
    assert all(isinstance(r["amount_due_xof"], int) for r in rows)


# --- Paiement en ligne


@pytest.mark.django_db
def test_dec130_an_online_upgrade_pays_the_prorata_and_switches_now(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    current = subscribe(approved_seller, 2)

    assert _start(seller_client, approved_seller, level=3).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert 0 < payment.amount_xof < 5_000
    assert online["amount_xof"] == payment.amount_xof  # Bictorys reçoit le prorata

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof))

    upgraded = payment.subscription
    upgraded.refresh_from_db()
    assert upgraded.status == "active"
    assert upgraded.ends_at == current.ends_at  # même échéance
    access = catalog_access_for(approved_seller)
    assert (access.level, access.unlimited) == (3, True)


@pytest.mark.django_db
def test_dec130_an_online_downgrade_starts_at_the_end_of_the_period(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    _past_commitment(approved_seller, subscribe)
    current = subscribe(approved_seller, 3)
    _start(seller_client, approved_seller, level=1)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert payment.amount_xof == 9_900

    _notify(_paid(payment.provider_reference, amount=9_900))

    lower = payment.subscription
    lower.refresh_from_db()
    assert lower.starts_at == current.ends_at
    assert catalog_access_for(approved_seller).level == 3  # le niveau 3 reste jusqu'à l'échéance


@pytest.mark.django_db
def test_dec130_an_upgrade_paid_after_the_due_date_is_not_activated(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    subscribe(approved_seller, 2)
    _start(seller_client, approved_seller, level=3)
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    Subscription.objects.filter(pk=payment.subscription_id).update(
        ends_at=timezone.now() - timedelta(minutes=1)
    )

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof))

    payment.refresh_from_db()
    assert payment.status == "succeeded"
    assert payment.subscription.status == "cancelled"
    assert AuditEvent.objects.filter(action="subscription.upgrade_paid_too_late").exists()


# --- Activation par l'admin (paiement reçu par WhatsApp)


@pytest.mark.django_db
def test_dec130_admin_upgrade_uses_the_same_prorata(approved_seller, subscribe, admin_user):
    current = subscribe(approved_seller, 1)

    upgraded = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=4,
        months=1,
        start="upgrade",
        method="wave",
        reference="WAVE-123",
    )

    assert upgraded.starts_at <= timezone.now() and upgraded.ends_at == current.ends_at
    payment = upgraded.payments.get()
    assert 0 < payment.amount_xof < 15_000  # différence 24 900 - 9 900, moins d'un mois
    assert payment.amount_xof == upgraded.price_xof
    assert catalog_access_for(approved_seller).level == 4


@pytest.mark.django_db
def test_dec130_admin_upgrade_needs_a_lower_live_subscription(
    approved_seller, subscribe, admin_user
):
    from apps.subscriptions.services import SubscriptionError

    subscribe(approved_seller, 3)
    with pytest.raises(SubscriptionError) as error:
        activate_subscription(
            approved_seller,
            admin=admin_user,
            level=2,
            months=1,
            start="upgrade",
            method="wave",
            reference="WAVE-124",
        )
    assert error.value.code == "no_upgrade"


# --- DEC-138 : 3 mois minimum avant de baisser de niveau


@pytest.mark.django_db
def test_dec138_no_downgrade_during_the_first_3_months(approved_seller, subscribe):
    now = timezone.now()
    first = subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=20)
    )
    plans = {p.level: p for p in SubscriptionPlan.objects.all()}

    lower = quote(approved_seller, plans[1], now)
    same = quote(approved_seller, plans[3], now)
    higher = quote(approved_seller, plans[4], now)

    from apps.core.working_time import add_months

    assert (lower.allowed, lower.available_from) == (False, add_months(first.starts_at, 3))
    assert same.allowed and higher.allowed  # renouveler ou monter reste possible


@pytest.mark.django_db
def test_dec138_the_downgrade_opens_when_the_period_ends_after_3_months(approved_seller, subscribe):
    """La descente prend effet à l'échéance : possible si cette échéance tombe après 3 mois."""
    now = timezone.now()
    subscribe(
        approved_seller,
        3,
        starts_at=now - timedelta(days=95),
        ends_at=now - timedelta(days=65),
        status="expired",
    )
    subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=5), ends_at=now + timedelta(days=25)
    )

    lower = quote(approved_seller, SubscriptionPlan.objects.get(level=1), now)

    assert (lower.allowed, lower.available_from) == (True, None)


@pytest.mark.django_db
def test_dec138_an_online_downgrade_is_refused_before_3_months(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    subscribe(approved_seller, 3)

    response = _start(seller_client, approved_seller, level=1)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "minimum_commitment"
    assert response.json()["error"]["details"]["available_from"]
    assert not SubscriptionPayment.objects.exists()


@pytest.mark.django_db
def test_dec138_the_options_say_when_the_downgrade_opens(approved_seller, subscribe, seller_client):
    subscribe(approved_seller, 2)

    rows = {r["level"]: r for r in seller_client(approved_seller).get(OPTIONS).json()}

    assert rows[1]["allowed"] is False and rows[1]["available_from"]
    assert rows[2]["allowed"] is True and rows[2]["available_from"] is None
