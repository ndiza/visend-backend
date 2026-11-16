import pytest
from django.db import IntegrityError, transaction

from apps.catalog.models import Product
from apps.core.models import AppendOnlyError
from apps.orders.models import Order, OrderItem, OrderStatusEvent


def _item(order, product, quantity=1, **overrides):
    values = {
        "order": order,
        "product": product,
        "quantity": quantity,
        "unit_price_xof": product.price_xof,
        "unit_commission_xof": product.commission_xof,
    }
    values.update(overrides)
    return OrderItem.objects.create(**values)


@pytest.fixture
def bag(db):
    return Product.objects.create(
        name="Sac", description="Sac", price_xof=10_000, commission_xof=2_000
    )


def test_dec64_a_new_order_starts_as_new_with_a_public_id(make_order):
    order = make_order()

    assert order.status == Order.Status.NEW
    assert order.public_id is not None


def test_dec64_unknown_status_is_rejected(make_order):
    order = make_order()
    order.status = "lost"

    with pytest.raises(IntegrityError), transaction.atomic():
        order.save()


def test_dec50_an_order_in_dakar_has_no_transport_fee(make_order):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_order(transport_fee_xof=1_000)


def test_dec54_an_order_outside_dakar_keeps_the_city_fee(make_order, thies):
    order = make_order(delivery_city=thies, is_dakar=False, transport_fee_xof=2_500)

    assert order.transport_fee_xof == 2_500


def test_dec41_an_order_can_hold_several_products(make_order, product, bag):
    order = make_order()
    _item(order, product)
    _item(order, bag)

    assert order.items.count() == 2


def test_one_line_per_product_in_an_order(make_order, product):
    order = make_order()
    _item(order, product)

    with pytest.raises(IntegrityError), transaction.atomic():
        _item(order, product)


def test_dec43_the_client_cannot_keep_more_than_ordered(make_order, product):
    with pytest.raises(IntegrityError), transaction.atomic():
        _item(make_order(), product, quantity=2, quantity_kept=3)


def test_dec45_commission_is_due_per_unit_kept(make_order, product):
    """DEC-45 : 3 montres à 3 000 XOF de commission, 1 rendue → 6 000 XOF."""
    item = _item(make_order(), product, quantity=3, quantity_kept=2)

    assert item.commission_due_xof == 6_000


def test_dec45_no_commission_before_the_handover_is_recorded(make_order, product):
    assert _item(make_order(), product, quantity=3).commission_due_xof == 0


def test_dec64_partial_delivery_is_a_mention_not_a_status(make_order, product, bag):
    order = make_order(status=Order.Status.DELIVERED)
    _item(order, product, quantity_kept=1)
    _item(order, bag, quantity_kept=0)

    assert order.is_partially_delivered
    assert order.status == Order.Status.DELIVERED


def test_dec64_full_delivery_has_no_partial_mention(make_order, product):
    order = make_order()
    _item(order, product, quantity=2, quantity_kept=2)

    assert not order.is_partially_delivered


def test_dec64_status_history_is_append_only(make_order, admin_user):
    event = OrderStatusEvent.objects.create(
        order=make_order(), from_status="new", to_status="confirmed", actor=admin_user
    )

    event.to_status = "paid"
    with pytest.raises(AppendOnlyError):
        event.save()
