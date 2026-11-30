from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.logistics.models import CashRemittance, DeliveryCity, MobilePayment


def test_dec134_a_dakar_place_takes_the_fee_of_its_zone(dakar):
    assert (dakar.is_dakar, dakar.transport_fee_xof) == (True, 2_500)


def test_dec135_a_city_outside_dakar_pays_the_flat_fee(thies):
    assert (thies.is_dakar, thies.transport_fee_xof) == (False, 2_500)


@pytest.mark.django_db
def test_is_dakar_always_follows_the_zone():
    place = DeliveryCity.objects.create(name="Fass Delorme", zone_id=1, is_dakar=False)
    assert place.is_dakar is True


def test_dec46_a_remittance_is_confirmed_by_an_admin(make_order):
    now = timezone.now()

    with pytest.raises(IntegrityError), transaction.atomic():
        CashRemittance.objects.create(
            order=make_order(), amount_collected_xof=15_000, collected_at=now, remitted_at=now
        )


def test_dec46_remittance_cannot_precede_collection(make_order, admin_user):
    now = timezone.now()

    with pytest.raises(IntegrityError), transaction.atomic():
        CashRemittance.objects.create(
            order=make_order(),
            amount_collected_xof=15_000,
            collected_at=now,
            remitted_at=now - timedelta(hours=1),
            confirmed_by=admin_user,
        )


def _payment(order, reference, status="pending", confirmed_at=None):
    return MobilePayment.objects.create(
        order=order,
        provider="bictorys",
        provider_reference=reference,
        amount_xof=17_500,
        status=status,
        confirmed_at=confirmed_at,
    )


def test_dec53_an_order_is_paid_only_once(make_order, thies):
    order = make_order(delivery_city=thies, is_dakar=False, transport_fee_xof=2_500)
    _payment(order, "ref-1", status="expired")
    _payment(order, "ref-2", status="succeeded", confirmed_at=timezone.now())

    with pytest.raises(IntegrityError), transaction.atomic():
        _payment(order, "ref-3", status="succeeded", confirmed_at=timezone.now())


def test_dec56_a_received_payment_has_a_confirmation_date(make_order):
    with pytest.raises(IntegrityError), transaction.atomic():
        _payment(make_order(), "ref-1", status="succeeded")


def test_a_payment_reference_is_used_once(make_order):
    _payment(make_order(), "ref-1")

    with pytest.raises(IntegrityError), transaction.atomic():
        _payment(make_order(), "ref-1")
