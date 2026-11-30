"""Récapitulatif avant validation (SC-14) : mêmes montants que la commande, rien de créé."""

from apps.catalog.models import Product
from apps.inventory.models import StockMovement
from apps.orders.models import Order
from apps.orders.tests.test_create_order import URL, _payload

QUOTE = f"{URL}/quote"


def _items(*lines):
    return [{"product_id": str(p.public_id), "quantity": q} for p, q in lines]


def test_dec55_the_quote_matches_the_order_that_will_be_created(client, watch, bag, thies):
    quote = client.post(
        QUOTE, {"items": _items((watch, 2), (bag, 1)), "delivery_city_id": thies.id}, format="json"
    ).json()
    order = client.post(URL, _payload(thies, (watch, 2), (bag, 1)), format="json").json()

    money = ("products_xof", "transport_xof", "to_announce_xof", "expected_commission_xof")
    assert {k: quote[k] for k in money} == {k: order["totals"][k] for k in money}
    assert quote["city"] == {"id": thies.id, "name": "Thiès", "is_dakar": False}
    assert quote["lines"][0] == {
        "product_id": str(watch.public_id),
        "product_name": "Montre",
        "quantity": 2,
        "unit_price_xof": 15_000,
        "unit_commission_xof": 3_000,
        "stock_available": 5,
        "price_xof": 30_000,
        "commission_xof": 6_000,
    }


def test_the_quote_creates_and_reserves_nothing(client, watch, dakar):
    client.post(QUOTE, {"items": _items((watch, 2)), "delivery_city_id": dakar.id}, format="json")

    assert Order.objects.count() == 0
    assert StockMovement.objects.count() == 0
    watch.refresh_from_db()
    assert watch.stock_available == 5


def test_dec134_dakar_pays_its_zone_and_no_city_means_transport_unknown(client, watch, dakar):
    in_dakar = client.post(
        QUOTE, {"items": _items((watch, 1)), "delivery_city_id": dakar.id}, format="json"
    ).json()
    no_city = client.post(QUOTE, {"items": _items((watch, 1))}, format="json").json()

    assert (in_dakar["transport_xof"], in_dakar["to_announce_xof"]) == (2_500, 17_500)
    assert (no_city["transport_xof"], no_city["to_announce_xof"], no_city["city"]) == (
        None,
        15_000,
        None,
    )


def test_dec66_a_shortage_is_reported_without_failing(client, bag, dakar):
    body = client.post(
        QUOTE, {"items": _items((bag, 3)), "delivery_city_id": dakar.id}, format="json"
    ).json()

    assert body["shortages"] == {str(bag.public_id): {"requested": 3, "available": 2}}


def test_dec23_a_product_above_the_level_is_unknown(client, dakar):
    hidden = Product.objects.create(
        name="Drone",
        description="d",
        price_xof=150_000,
        commission_xof=20_000,
        stock_available=5,
        status="published",
    )

    response = client.post(QUOTE, {"items": _items((hidden, 1))}, format="json")

    assert response.json()["error"]["code"] == "unknown_product"
    assert "Drone" not in response.content.decode()


def test_same_input_checks_as_creation(client, watch):
    duplicate = client.post(QUOTE, {"items": _items((watch, 1), (watch, 2))}, format="json")
    unknown_city = client.post(
        QUOTE, {"items": _items((watch, 1)), "delivery_city_id": 999_999}, format="json"
    )

    assert duplicate.json()["error"]["code"] == "duplicate_product"
    assert unknown_city.json()["error"]["code"] == "unknown_city"


def test_a_visitor_cannot_ask_for_a_quote(watch):
    from rest_framework.test import APIClient

    assert APIClient().post(QUOTE, {"items": _items((watch, 1))}, format="json").status_code == 403
