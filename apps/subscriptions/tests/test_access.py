"""Accès du vendeur selon l'abonnement et le compte (DEC-75, DEC-80, DEC-144, DEC-145)."""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.subscriptions.selectors import catalog_access_for, renewal_reminder


def _period(subscribe, seller, level, *, ended_days_ago, status="active"):
    now = timezone.now()
    ends_at = now - timedelta(days=ended_days_ago)
    return subscribe(
        seller, level, starts_at=ends_at - timedelta(days=30), ends_at=ends_at, status=status
    )


def test_dec144_without_a_subscription_nothing_is_visible_nor_orderable(
    approved_seller, product, seller_client
):
    """DEC-144 : plus d'essai gratuit ; aucun produit tant qu'il n'y a pas d'abonnement."""
    access = catalog_access_for(approved_seller)
    client = seller_client(approved_seller)

    assert (access.subscription_state, access.level) == ("none", None)
    assert (access.can_order, access.reason) == (False, "no_subscription")
    assert client.get("/api/v1/seller/products").json()["count"] == 0
    assert client.get(f"/api/v1/seller/products/{product.public_id}").status_code == 404


def test_an_old_finished_subscription_gives_no_access(approved_seller, subscribe):
    _period(subscribe, approved_seller, 2, ended_days_ago=40, status="expired")

    access = catalog_access_for(approved_seller)

    assert access.subscription_state == "expired"
    assert access.can_order is False


def test_dec136_the_threshold_comes_from_the_level_even_for_several_months(
    approved_seller, subscribe
):
    subscription = subscribe(approved_seller, 1)
    subscription.price_xof = 9_900 * 3  # 3 mois payés d'un coup
    subscription.save()

    assert catalog_access_for(approved_seller).commission_below_xof == 10_000


def test_active_subscription_of_an_approved_seller_allows_ordering(approved_seller, subscribe):
    subscribe(approved_seller, 2)

    access = catalog_access_for(approved_seller)

    assert (access.level, access.commission_below_xof) == (2, 15_000)
    assert access.subscription_state == "active"
    assert (access.can_order, access.reason) == (True, "ok")


def test_dec75_unapproved_seller_sees_the_catalog_but_cannot_order(seller, subscribe):
    subscribe(seller, 1)

    access = catalog_access_for(seller)

    assert access.commission_below_xof == 10_000
    assert (access.can_order, access.reason) == (False, "account_pending_review")


def test_dec145_five_days_of_grace_after_the_due_date_then_cut(approved_seller, subscribe):
    subscription = _period(subscribe, approved_seller, 3, ended_days_ago=10)

    during = catalog_access_for(approved_seller, subscription.ends_at + timedelta(days=4))
    assert during.subscription_state == "grace"
    assert (during.can_order, during.level) == (True, 3)

    after = catalog_access_for(approved_seller, subscription.ends_at + timedelta(days=5, seconds=1))
    assert after.subscription_state == "expired"
    assert (after.can_order, after.reason) == (False, "subscription_expired")


def test_dec145_once_cut_the_seller_sees_no_product(
    approved_seller, subscribe, product, seller_client
):
    _period(subscribe, approved_seller, 3, ended_days_ago=6)

    client = seller_client(approved_seller)

    assert client.get("/api/v1/seller/products").json()["count"] == 0
    assert client.get(f"/api/v1/seller/products/{product.public_id}").status_code == 404


def test_dec73_the_most_recent_paid_period_sets_the_level(approved_seller, subscribe):
    _period(subscribe, approved_seller, 4, ended_days_ago=40, status="expired")
    _period(subscribe, approved_seller, 1, ended_days_ago=5)

    assert catalog_access_for(approved_seller).level == 1


def test_unpaid_or_cancelled_subscriptions_are_ignored(approved_seller, subscribe):
    subscribe(approved_seller, 4, status="pending")
    subscribe(approved_seller, 3, status="cancelled")

    access = catalog_access_for(approved_seller)
    assert (access.subscription_state, access.level) == ("none", None)  # DEC-144


def test_a_period_that_has_not_started_yet_is_ignored(approved_seller, subscribe):
    now = timezone.now()
    subscribe(
        approved_seller,
        2,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=31),
    )

    assert catalog_access_for(approved_seller).level is None


def test_access_endpoint_reports_the_state_for_banners(approved_seller, subscribe, seller_client):
    subscribe(approved_seller, 2)

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["level"] == 2
    assert data["subscription_state"] == "active"
    assert data["can_order"] is True
    assert data["can_upgrade"] is True


@pytest.mark.parametrize(("level", "expected"), [(1, True), (3, True), (4, False)])
def test_dec83_the_upgrade_prompt_disappears_at_the_top_level(
    approved_seller, subscribe, seller_client, level, expected
):
    subscribe(approved_seller, level)

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["can_upgrade"] is expected


def test_dec80_a_suspended_seller_sees_no_catalog_and_cannot_order(
    approved_seller, subscribe, product, seller_client
):
    subscribe(approved_seller, 4)
    approved_seller.status = SellerProfile.Status.SUSPENDED
    approved_seller.save()

    access = catalog_access_for(approved_seller)
    client = seller_client(approved_seller)

    assert access.level is None
    assert (access.can_order, access.reason) == (False, "account_suspended")
    assert client.get("/api/v1/seller/products").json()["count"] == 0
    assert client.get(f"/api/v1/seller/products/{product.public_id}").status_code == 404
    assert client.get("/api/v1/seller/access").json()["reason"] == "account_suspended"


@pytest.mark.parametrize(
    ("ends_in", "expected"),
    [
        (timedelta(days=7), None),
        (timedelta(days=6), None),
        (timedelta(days=5), "soon"),
        (timedelta(days=2), "soon"),
        (timedelta(hours=10), "today"),
    ],
)
def test_dec145_renewal_reminder_five_days_before_and_on_the_day(
    approved_seller, subscribe, ends_in, expected
):
    # Lundi 8 h (heure de Dakar = UTC) : « today » tombe bien le même jour.
    now = datetime(2026, 11, 16, 8, 0, tzinfo=UTC)
    subscribe(approved_seller, 2, starts_at=now - timedelta(days=20), ends_at=now + ends_in)

    access = catalog_access_for(approved_seller, now)

    assert renewal_reminder(approved_seller, access, now) == expected


def test_i1_no_renewal_reminder_banner_once_the_next_period_is_already_paid(
    approved_seller, subscribe, seller_client, admin_user
):
    """I1/B2 : la bannière `/seller/access` ne doit pas pousser à payer deux fois si la
    période suivante est déjà payée (même règle que l'e-mail, via `renewal_reminder`)."""
    from apps.subscriptions.services import activate_subscription

    now = timezone.now()
    # Échéance dans 2 jours (cas « soon ») : sans le correctif, la bannière s'afficherait.
    subscribe(approved_seller, 2, ends_at=now + timedelta(days=2))
    activate_subscription(
        approved_seller,
        admin=admin_user,
        level=2,
        months=1,
        start="after_current",
        method="wave",
        reference="WV-NEXT-BANNER",
    )

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["subscription_state"] == "active"
    assert data["renewal_reminder"] is None


def test_no_renewal_reminder_once_cut(approved_seller, subscribe, seller_client):
    _period(subscribe, approved_seller, 2, ended_days_ago=6)

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["subscription_state"] == "expired"
    assert data["renewal_reminder"] is None
