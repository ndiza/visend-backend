"""File des commandes côté admin (F-ORD-04, DEC-52, DEC-64, DEC-65)."""

import pytest
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.catalog.models import Product
from apps.orders.models import Order
from apps.orders.services import CustomerInfo, OrderLineRequest, create_order

URL = "/api/v1/admin/orders"


@pytest.fixture
def admin_client(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def watch(db):
    return Product.objects.create(
        name="Montre",
        description="d",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=10,
        status="published",
    )


@pytest.fixture
def make_order(make_ordering_seller, watch, dakar):
    seller = make_ordering_seller(level=1)

    def _make(city=dakar):
        return create_order(
            seller=seller,
            lines=[OrderLineRequest(watch.public_id, 1)],
            customer=CustomerInfo("Awa", "+221770000001", "Médina", "Mosquée"),
            delivery_city_id=city.id,
            client_confirmed=True,
        ).order

    return _make


def _step(client, order, **payload):
    return client.post(f"{URL}/{order.public_id}/transitions", payload, format="json")


def test_the_admin_sees_all_orders_oldest_first_with_the_seller(admin_client, make_order):
    first, second = make_order(), make_order()

    results = admin_client.get(URL).json()["results"]

    assert [r["id"] for r in results] == [str(first.public_id), str(second.public_id)]
    assert results[0]["seller"]["full_name"]


def test_filters_by_zone_and_status(admin_client, make_order, thies):
    make_order()
    outside = make_order(city=thies)

    body = admin_client.get(f"{URL}?zone=outside&status=new").json()

    assert [r["id"] for r in body["results"]] == [str(outside.public_id)]


def test_p02_a_malformed_seller_filter_returns_an_empty_list_not_a_500(admin_client, make_order):
    """P-02 : `?seller=` qui n'est pas un UUID doit renvoyer une liste vide, comme pour
    `category` sur `admin/products` (catalog/api/admin_views.py), jamais une 500."""
    make_order()

    response = admin_client.get(f"{URL}?seller=zz")

    assert response.status_code == 200
    assert response.json()["results"] == []


def test_filters_by_seller_with_a_valid_identifier(admin_client, make_order):
    order = make_order()

    response = admin_client.get(f"{URL}?seller={order.seller.public_id}")

    assert response.status_code == 200
    assert [r["id"] for r in response.json()["results"]] == [str(order.public_id)]


def test_dec64_confirm_prepare_and_ship_with_a_carrier(admin_client, make_order, thies):
    order = make_order(city=thies)
    _step(admin_client, order, to_status="confirmed")
    _step(admin_client, order, to_status="preparing")

    body = _step(
        admin_client,
        order,
        to_status="shipping",
        carrier_kind="external_carrier",
        carrier_name="Car Rapide Express",
    ).json()

    assert body["status"] == "shipping"
    assert body["carrier"] == {"kind": "external_carrier", "name": "Car Rapide Express"}
    assert AuditEvent.objects.filter(action="order.transition").count() == 3


def test_dec52_shipping_requires_a_carrier(admin_client, make_order):
    order = make_order()
    _step(admin_client, order, to_status="confirmed")
    _step(admin_client, order, to_status="preparing")

    response = _step(admin_client, order, to_status="shipping")

    assert response.json()["error"]["code"] == "carrier_required"
    # P-10 (rapport marque) : aucun code interne (DEC-xx) affiché à l'écran.
    assert "DEC-" not in response.json()["error"]["message"]


def test_a_refused_step_does_not_record_the_carrier(admin_client, make_order):
    order = make_order()  # encore « Nouvelle » : l'expédition est impossible

    response = _step(admin_client, order, to_status="shipping", carrier_kind="visend_courier")

    assert response.json()["error"]["code"] == "invalid_transition"
    order.refresh_from_db()
    assert order.carrier_kind == ""
    assert not AuditEvent.objects.exists()


def test_dec65_the_admin_cancels_during_preparation(admin_client, make_order, watch):
    order = make_order()
    _step(admin_client, order, to_status="confirmed")
    _step(admin_client, order, to_status="preparing")

    body = _step(admin_client, order, to_status="cancelled").json()

    assert body["status"] == "cancelled"
    watch.refresh_from_db()
    assert watch.stock_available == 10


@pytest.mark.parametrize("target", ["delivered", "paid"])
def test_delivery_and_payment_steps_are_not_available_here(admin_client, make_order, target):
    response = _step(admin_client, make_order(), to_status=target)

    assert response.status_code == 400
    assert Order.objects.get().status == "new"


def test_a_seller_cannot_use_the_admin_order_routes(
    make_order, make_ordering_seller, seller_client
):
    order = make_order()
    client = seller_client(make_ordering_seller(level=4))

    assert client.get(URL).status_code == 403
    assert _step(client, order, to_status="confirmed").status_code == 403
    order.refresh_from_db()
    assert order.status == "new"


def test_p06_the_query_count_does_not_grow_with_the_number_of_orders(
    admin_client, make_order, django_assert_max_num_queries
):
    """P-06 (relecture, 22/12) : 67 requêtes étaient mesurées pour 20 lignes. Avec
    `select_related`/`Prefetch`, le nombre de requêtes doit rester borné, qu'il y ait 2 ou
    10 commandes dans la page (`page_size` couvre les deux)."""
    for _ in range(2):
        make_order()
    with django_assert_max_num_queries(20) as few:
        admin_client.get(f"{URL}?page_size=20")
    few_count = len(few.captured_queries)

    for _ in range(8):
        make_order()
    with django_assert_max_num_queries(20) as many:
        response = admin_client.get(f"{URL}?page_size=20")
    many_count = len(many.captured_queries)

    assert response.json()["count"] == 10
    assert many_count == few_count
