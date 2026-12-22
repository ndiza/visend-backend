"""Étapes, annulation et isolation des commandes (DEC-64, DEC-65, DEC-69)."""

import pytest

from apps.accounts.models import SellerProfile
from apps.catalog.models import Product
from apps.inventory.models import StockMovement
from apps.orders.models import Order
from apps.orders.services import (
    CustomerInfo,
    OrderError,
    OrderLineRequest,
    cancel_order_by_admin,
    create_order,
    transition,
)

URL = "/api/v1/seller/orders"


@pytest.fixture
def watch(db):
    return Product.objects.create(
        name="Montre",
        description="d",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=5,
        status="published",
    )


@pytest.fixture
def seller(make_ordering_seller):
    return make_ordering_seller(level=1)


@pytest.fixture
def order(seller, watch, dakar):
    return create_order(
        seller=seller,
        lines=[OrderLineRequest(watch.public_id, 2)],
        customer=CustomerInfo("Awa", "+221770000001", "Médina", "Mosquée"),
        delivery_city_id=dakar.id,
        client_confirmed=True,
    ).order


def _stock(product):
    product.refresh_from_db()
    return product.stock_available


def test_dec65_the_seller_cancels_a_new_order_and_the_stock_comes_back(
    order, watch, seller, seller_client
):
    assert _stock(watch) == 3

    response = seller_client(seller).post(f"{URL}/{order.public_id}/cancel")

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert _stock(watch) == 5
    release = StockMovement.objects.get(reason="release")
    assert (release.delta, release.order_id) == (2, order.id)


def test_dec65_the_seller_can_still_cancel_a_confirmed_order(
    order, admin_user, seller, seller_client
):
    transition(order, Order.Status.CONFIRMED, actor=admin_user)

    assert seller_client(seller).post(f"{URL}/{order.public_id}/cancel").status_code == 200


def test_p03_a_suspended_seller_cannot_cancel_a_new_order(order, seller, seller_client):
    """P-03, DEC-80, DEC-163 : un vendeur suspendu garde un historique en lecture seule ;
    seul l'admin décide, au cas par cas, du sort des commandes en cours."""
    seller.status = SellerProfile.Status.SUSPENDED
    seller.save()

    response = seller_client(seller).post(f"{URL}/{order.public_id}/cancel")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_suspended"
    order.refresh_from_db()
    assert order.status == Order.Status.NEW


def test_p03_a_suspended_seller_sees_can_cancel_false(order, seller, seller_client):
    seller.status = SellerProfile.Status.SUSPENDED
    seller.save()

    response = seller_client(seller).get(f"{URL}/{order.public_id}")

    assert response.json()["can_cancel"] is False


def test_dec65_once_in_preparation_only_the_admin_can_cancel(
    order, admin_user, watch, seller, seller_client
):
    transition(order, Order.Status.CONFIRMED, actor=admin_user)
    transition(order, Order.Status.PREPARING, actor=admin_user)

    response = seller_client(seller).post(f"{URL}/{order.public_id}/cancel")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cancellation_not_allowed"

    cancel_order_by_admin(order, admin=admin_user)
    assert order.status == Order.Status.CANCELLED
    assert _stock(watch) == 5


def test_dec65_no_cancellation_after_shipping(order, admin_user):
    for step in ("confirmed", "preparing", "shipping"):
        transition(order, step, actor=admin_user)

    with pytest.raises(OrderError) as exc:
        cancel_order_by_admin(order, admin=admin_user)
    assert exc.value.code == "cancellation_not_allowed"


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ([], "shipping"),  # on ne saute pas d'étape
        ([], "paid"),
        (["confirmed", "preparing", "shipping"], "paid"),  # payée seulement après livraison
        (["confirmed", "preparing", "shipping", "delivered"], "cancelled"),
    ],
)
def test_dec64_forbidden_transitions_are_refused(order, admin_user, path, target):
    for step in path:
        transition(order, step, actor=admin_user)

    with pytest.raises(OrderError) as exc:
        transition(order, target, actor=admin_user)
    assert exc.value.code == "invalid_transition"


def test_dec64_the_full_happy_path_is_recorded(order, admin_user, seller, seller_client):
    for step in ("confirmed", "preparing", "shipping", "delivered", "paid", "commission_paid"):
        transition(order, step, actor=admin_user)

    history = seller_client(seller).get(f"{URL}/{order.public_id}").json()["history"]

    assert [h["to"] for h in history] == [
        "new",
        "confirmed",
        "preparing",
        "shipping",
        "delivered",
        "paid",
        "commission_paid",
    ]


def test_dec69_a_failed_delivery_keeps_the_stock_reserved(order, admin_user, watch):
    for step in ("confirmed", "preparing", "shipping", "delivery_failed"):
        transition(order, step, actor=admin_user)

    assert _stock(watch) == 3  # le colis est encore chez le livreur


def test_dec69_the_stock_is_released_when_the_parcel_is_back(order, admin_user, watch):
    for step in ("confirmed", "preparing", "shipping", "delivery_failed", "returned"):
        transition(order, step, actor=admin_user)

    assert _stock(watch) == 5
    assert StockMovement.objects.filter(reason="return", order=order).count() == 1


def test_dec64_a_new_attempt_after_a_failure_is_possible(order, admin_user):
    for step in ("confirmed", "preparing", "shipping", "delivery_failed", "shipping"):
        transition(order, step, actor=admin_user)

    assert order.status == Order.Status.SHIPPING


def test_dec48_the_delivered_label_depends_on_the_zone(
    order, admin_user, seller, seller_client, watch, thies
):
    for step in ("confirmed", "preparing", "shipping", "delivered"):
        transition(order, step, actor=admin_user)
    outside = create_order(
        seller=seller,
        lines=[OrderLineRequest(watch.public_id, 1)],
        customer=CustomerInfo("Awa", "+221770000001", "Médina", "Mosquée"),
        delivery_city_id=thies.id,
        client_confirmed=True,
    ).order
    for step in ("confirmed", "preparing", "shipping", "delivered"):
        transition(outside, step, actor=admin_user)

    labels = {o["id"]: o["status_label"] for o in seller_client(seller).get(URL).json()["results"]}

    assert labels[str(order.public_id)] == "Livrée, en attente de remise"
    assert labels[str(outside.public_id)] == "Livrée, en attente de paiement"


# --- Suite obligatoire « isolation entre vendeurs » (testing-strategy §4)


@pytest.fixture
def other_client(make_ordering_seller, seller_client):
    return seller_client(make_ordering_seller(level=4))


def test_isolation_another_seller_does_not_see_the_order_in_the_list(order, other_client):
    assert other_client.get(URL).json()["count"] == 0


def test_isolation_another_seller_gets_404_on_the_detail(order, other_client):
    assert other_client.get(f"{URL}/{order.public_id}").status_code == 404


def test_isolation_another_seller_cannot_cancel(order, other_client, watch):
    assert other_client.post(f"{URL}/{order.public_id}/cancel").status_code == 404
    order.refresh_from_db()
    assert order.status == Order.Status.NEW
    assert _stock(watch) == 3


def test_status_filter(order, seller, seller_client, watch, dakar):
    cancelled = create_order(
        seller=seller,
        lines=[OrderLineRequest(watch.public_id, 1)],
        customer=CustomerInfo("Awa", "+221770000001", "Médina", "Mosquée"),
        delivery_city_id=dakar.id,
        client_confirmed=True,
    ).order
    transition(cancelled, Order.Status.CANCELLED, actor=seller.user)

    response = seller_client(seller).get(f"{URL}?status=new")

    assert [o["id"] for o in response.json()["results"]] == [str(order.public_id)]
