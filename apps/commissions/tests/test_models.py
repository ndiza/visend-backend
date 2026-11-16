import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.commissions.models import Commission, Payout


def _commission(order, **overrides):
    values = {
        "order": order,
        "seller": order.seller,
        "amount_xof": 3_000,
        "due_at": timezone.now(),
    }
    values.update(overrides)
    return Commission.objects.create(**values)


def _payout(seller, admin_user):
    return Payout.objects.create(
        seller=seller,
        amount_xof=3_000,
        provider="bictorys",
        payout_wallet="wave",
        payout_phone="+221770000002",
        approved_by=admin_user,
    )


def test_dec62_a_commission_cannot_be_approved_without_an_admin(make_order):
    with pytest.raises(IntegrityError), transaction.atomic():
        _commission(make_order(), status=Commission.Status.APPROVED)


def test_dec62_an_admin_approves_the_commission(make_order, admin_user):
    commission = _commission(
        make_order(), status="approved", approved_by=admin_user, approved_at=timezone.now()
    )

    assert commission.status == "approved"


def test_a_paid_commission_is_linked_to_its_payout(make_order, admin_user):
    with pytest.raises(IntegrityError), transaction.atomic():
        _commission(make_order(), status="paid", approved_by=admin_user, approved_at=timezone.now())


def test_dec62_one_payout_can_cover_several_commissions(make_order, seller, admin_user):
    payout = _payout(seller, admin_user)
    for _ in range(2):
        _commission(
            make_order(),
            status="paid",
            approved_by=admin_user,
            approved_at=timezone.now(),
            payout=payout,
        )

    assert payout.commissions.count() == 2


def test_one_commission_per_order(make_order):
    order = make_order()
    _commission(order)

    with pytest.raises(IntegrityError), transaction.atomic():
        _commission(order)


def test_br_pay_09_each_payout_has_a_unique_idempotency_key(seller, admin_user):
    first = _payout(seller, admin_user)
    second = _payout(seller, admin_user)

    assert first.idempotency_key != second.idempotency_key
