import pytest
from django.db import IntegrityError, transaction

from apps.core.models import AppendOnlyError
from apps.inventory.models import StockMovement


def test_br_pay_10_stock_movements_cannot_be_modified_or_deleted(product, admin_user):
    """BR-PAY-10 : journal en ajout seul ; une correction est une nouvelle écriture."""
    movement = StockMovement.objects.create(
        product=product, delta=5, reason="entry", author=admin_user
    )

    movement.note = "falsifié"
    with pytest.raises(AppendOnlyError):
        movement.save()
    with pytest.raises(AppendOnlyError):
        movement.delete()


def test_a_zero_movement_is_rejected(product):
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(product=product, delta=0, reason="correction")


def test_dec66_a_reservation_decreases_stock_and_names_its_order(product, make_order):
    order = make_order()

    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(product=product, delta=2, reason="reservation", order=order)
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(product=product, delta=-2, reason="reservation")

    StockMovement.objects.create(product=product, delta=-2, reason="reservation", order=order)


def test_dec69_a_return_to_the_warehouse_increases_stock(product, make_order):
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(product=product, delta=-1, reason="return", order=make_order())
