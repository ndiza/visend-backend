import pytest
from django.db import IntegrityError, transaction

from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan


@pytest.mark.django_db
def test_dec14_the_four_levels_exist_with_their_prices():
    """DEC-14, DEC-18 : 4 niveaux mensuels, nommés « Niveau 1 » à « Niveau 4 » (PD-01)."""
    plans = list(SubscriptionPlan.objects.values_list("level", "label", "price_xof"))

    assert plans == [
        (1, "Niveau 1", 9_900),
        (2, "Niveau 2", 14_900),
        (3, "Niveau 3", 19_900),
        (4, "Niveau 4", 24_900),
    ]


@pytest.mark.django_db
def test_a_fifth_level_is_rejected():
    with pytest.raises(IntegrityError), transaction.atomic():
        SubscriptionPlan.objects.create(level=5, label="Niveau 5", price_xof=29_900)


def _subscription(seller, status="active"):
    return Subscription.objects.create(seller=seller, plan_id=1, price_xof=9_900, status=status)


def test_only_one_active_subscription_per_seller(seller):
    _subscription(seller)

    with pytest.raises(IntegrityError), transaction.atomic():
        _subscription(seller)


def test_past_subscriptions_do_not_block_a_new_active_one(seller):
    _subscription(seller, status="expired")
    _subscription(seller, status="expired")

    assert _subscription(seller).status == "active"


def test_a_replayed_payment_reference_is_rejected(seller):
    """Un webhook rejoué n'active pas deux périodes."""
    subscription = _subscription(seller, status="pending")
    SubscriptionPayment.objects.create(
        subscription=subscription, provider="bictorys", provider_reference="ref-1", amount_xof=9_900
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        SubscriptionPayment.objects.create(
            subscription=subscription,
            provider="bictorys",
            provider_reference="ref-1",
            amount_xof=9_900,
        )
