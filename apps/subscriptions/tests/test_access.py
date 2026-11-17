"""Accès du vendeur selon l'abonnement et la validation du compte (DEC-70, DEC-73, DEC-75)."""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.subscriptions.selectors import catalog_access_for, renewal_reminder


@pytest.fixture
def approved_seller(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    return seller


def _period(subscribe, seller, level, *, ended_days_ago, status="active"):
    now = timezone.now()
    ends_at = now - timedelta(days=ended_days_ago)
    return subscribe(
        seller, level, starts_at=ends_at - timedelta(days=30), ends_at=ends_at, status=status
    )


def test_no_subscription_gives_no_level_and_no_order(seller):
    access = catalog_access_for(seller)

    assert access.level is None
    assert access.visibility_threshold_xof is None
    assert access.can_order is False
    assert access.reason == "no_subscription"


def test_active_subscription_of_an_approved_seller_allows_ordering(approved_seller, subscribe):
    subscribe(approved_seller, 2)

    access = catalog_access_for(approved_seller)

    assert (access.level, access.visibility_threshold_xof) == (2, 14_900)
    assert access.subscription_state == "active"
    assert (access.can_order, access.reason) == (True, "ok")


def test_dec75_unapproved_seller_sees_the_catalog_but_cannot_order(seller, subscribe):
    subscribe(seller, 1)

    access = catalog_access_for(seller)

    assert access.visibility_threshold_xof == 9_900
    assert (access.can_order, access.reason) == (False, "account_pending_review")


def test_dec70_three_days_of_grace_after_the_end_date(approved_seller, subscribe):
    _period(subscribe, approved_seller, 3, ended_days_ago=2)

    access = catalog_access_for(approved_seller)

    assert access.subscription_state == "grace"
    assert access.can_order is True
    assert access.grace_until == access.ends_at + timedelta(days=3)


def test_dec70_dec73_after_grace_last_paid_level_is_visible_without_ordering(
    approved_seller, subscribe
):
    _period(subscribe, approved_seller, 3, ended_days_ago=4)

    access = catalog_access_for(approved_seller)

    assert access.subscription_state == "expired"
    assert access.visibility_threshold_xof == 19_900
    assert (access.can_order, access.reason) == (False, "subscription_expired")


def test_dec70_grace_boundary_is_inclusive(approved_seller, subscribe):
    subscription = _period(subscribe, approved_seller, 1, ended_days_ago=10)
    exactly_end_of_grace = subscription.ends_at + timedelta(days=3)

    assert catalog_access_for(approved_seller, exactly_end_of_grace).can_order is True
    later = exactly_end_of_grace + timedelta(seconds=1)
    assert catalog_access_for(approved_seller, later).can_order is False


def test_dec73_the_most_recent_paid_period_sets_the_level(approved_seller, subscribe):
    _period(subscribe, approved_seller, 4, ended_days_ago=40, status="expired")
    _period(subscribe, approved_seller, 1, ended_days_ago=5)

    assert catalog_access_for(approved_seller).level == 1


def test_unpaid_or_cancelled_subscriptions_are_ignored(approved_seller, subscribe):
    subscribe(approved_seller, 4, status="pending")
    subscribe(approved_seller, 3, status="cancelled")

    assert catalog_access_for(approved_seller).level is None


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
    _period(subscribe, approved_seller, 2, ended_days_ago=1)

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["level"] == 2
    assert data["subscription_state"] == "grace"
    assert data["can_order"] is True
    assert data["grace_until"] is not None
    assert data["can_upgrade"] is True


@pytest.mark.parametrize(("level", "expected"), [(1, True), (3, True), (4, False)])
def test_dec83_the_upgrade_prompt_disappears_at_the_top_level(
    approved_seller, subscribe, seller_client, level, expected
):
    subscribe(approved_seller, level)

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["can_upgrade"] is expected


def test_no_upgrade_prompt_without_a_subscription(approved_seller, seller_client):
    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["can_upgrade"] is False


def test_dec80_a_suspended_seller_sees_no_catalog_and_cannot_order(
    approved_seller, subscribe, product, seller_client
):
    subscribe(approved_seller, 4)
    approved_seller.status = SellerProfile.Status.SUSPENDED
    approved_seller.save()

    access = catalog_access_for(approved_seller)
    client = seller_client(approved_seller)

    assert access.visibility_threshold_xof is None
    assert (access.can_order, access.reason) == (False, "account_suspended")
    assert client.get("/api/v1/seller/products").json()["count"] == 0
    assert client.get(f"/api/v1/seller/products/{product.public_id}").status_code == 404
    assert client.get("/api/v1/seller/access").json()["reason"] == "account_suspended"


@pytest.mark.parametrize(
    ("ends_in", "expected"),
    [
        (timedelta(days=5), None),
        (timedelta(days=4), None),
        (timedelta(days=3), "soon"),
        (timedelta(days=1), "soon"),
        (timedelta(hours=10), "today"),
    ],
)
def test_dec71_renewal_reminder_three_days_before_and_on_the_day(
    approved_seller, subscribe, ends_in, expected
):
    # Lundi 8 h (heure de Dakar = UTC) : « today » tombe bien le même jour.
    now = datetime(2026, 11, 16, 8, 0, tzinfo=UTC)
    subscribe(approved_seller, 2, starts_at=now - timedelta(days=20), ends_at=now + ends_in)

    access = catalog_access_for(approved_seller, now)

    assert renewal_reminder(access, now) == expected


def test_no_renewal_reminder_during_grace(approved_seller, subscribe, seller_client):
    _period(subscribe, approved_seller, 2, ended_days_ago=1)

    data = seller_client(approved_seller).get("/api/v1/seller/access").json()

    assert data["subscription_state"] == "grace"
    assert data["renewal_reminder"] is None
