"""Création d'une commande par un vendeur (F-ORD-01)."""

import uuid

import pytest

from apps.accounts.models import SellerProfile
from apps.catalog.models import Product
from apps.inventory.models import StockMovement
from apps.orders.models import Order, OrderStatusEvent

URL = "/api/v1/seller/orders"


def _payload(city, *lines):
    return {
        "items": [{"product_id": str(p.public_id), "quantity": q} for p, q in lines],
        "customer": {
            "name": "Awa Diop",
            "phone": "+221770000001",
            "address": "Médina, rue 11",
            "landmark": "Près de la mosquée",
            "preferred_delivery_slot": "Après 17 h",
        },
        "delivery_city_id": city.id,
        "client_confirmed": True,
    }


def test_dec41_dec55_an_order_outside_dakar_with_two_products(client, watch, bag, thies):
    response = client.post(URL, _payload(thies, (watch, 2), (bag, 1)), format="json")

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "new"
    assert body["totals"] == {
        "products_xof": 52_000,
        "transport_xof": 2_500,
        "to_announce_xof": 54_500,
        "expected_commission_xof": 13_500,
        "counts_kept_only": False,
    }
    assert body["delivery"] == {"city": "Thiès", "is_dakar": False, "transport_fee_xof": 2_500}
    assert body["customer"]["preferred_delivery_slot"] == "Après 17 h"
    assert body["can_cancel"] is True


def test_dec134_the_customer_pays_the_dakar_zone_fee_on_top(client, watch, dakar):
    body = client.post(URL, _payload(dakar, (watch, 1)), format="json").json()

    assert body["totals"]["transport_xof"] == 2_500
    assert body["totals"]["to_announce_xof"] == 17_500
    # La commission du vendeur n'est pas touchée par la livraison.
    assert body["totals"]["expected_commission_xof"] == 3_000


def test_dec134_each_neighbourhood_pays_its_zone_fee(client, watch):
    from apps.logistics.models import DeliveryCity

    plateau = DeliveryCity.objects.get(name="Plateau")
    body = client.post(URL, _payload(plateau, (watch, 1)), format="json").json()

    assert body["totals"]["transport_xof"] == 1_500


def test_br_ord_09_prices_and_commissions_are_frozen_on_the_order(client, watch, dakar):
    order_id = client.post(URL, _payload(dakar, (watch, 1)), format="json").json()["id"]
    watch.price_xof, watch.commission_xof = 99_000, 9_000
    watch.save()

    item = client.get(f"{URL}/{order_id}").json()["items"][0]

    assert (item["unit_price_xof"], item["unit_commission_xof"]) == (15_000, 3_000)


def test_dec66_stock_is_reserved_at_creation(client, watch, bag, dakar):
    client.post(URL, _payload(dakar, (watch, 2), (bag, 1)), format="json")

    watch.refresh_from_db()
    bag.refresh_from_db()
    assert (watch.stock_available, bag.stock_available) == (3, 1)
    moves = StockMovement.objects.filter(reason="reservation").order_by("product_id")
    assert [(m.product_id, m.delta) for m in moves] == [(watch.id, -2), (bag.id, -1)]
    assert all(m.order_id is not None for m in moves)


def test_dec64_the_first_step_is_recorded_in_the_history(client, watch, dakar):
    order_id = client.post(URL, _payload(dakar, (watch, 1)), format="json").json()["id"]

    history = client.get(f"{URL}/{order_id}").json()["history"]

    assert [(h["from"], h["to"]) for h in history] == [("", "new")]


def test_dec66_insufficient_stock_refuses_the_whole_order(client, watch, bag, dakar):
    response = client.post(URL, _payload(dakar, (watch, 1), (bag, 3)), format="json")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "insufficient_stock"
    assert error["details"]["products"][str(bag.public_id)] == {"requested": 3, "available": 2}
    watch.refresh_from_db()
    assert watch.stock_available == 5  # rien n'a été réservé
    assert Order.objects.count() == 0


def test_abuse_2_an_out_of_level_product_cannot_be_ordered(client, dakar):
    """Abus n° 2 (BR-CAT-06) : niveau 2, produit à 15 000 XOF de commission → refus, rien créé."""
    hidden = Product.objects.create(
        name="Caché",
        description="d",
        price_xof=50_000,
        commission_xof=15_000,
        stock_available=5,
        status="published",
    )

    response = client.post(URL, _payload(dakar, (hidden, 1)), format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_product"
    hidden.refresh_from_db()
    assert hidden.stock_available == 5
    assert Order.objects.count() == 0
    assert OrderStatusEvent.objects.count() == 0


def test_an_unpublished_product_cannot_be_ordered(client, watch, dakar):
    watch.status = "archived"
    watch.save()

    response = client.post(URL, _payload(dakar, (watch, 1)), format="json")

    assert response.json()["error"]["code"] == "unknown_product"


def test_the_same_product_twice_is_refused(client, watch, dakar):
    response = client.post(URL, _payload(dakar, (watch, 1), (watch, 2)), format="json")

    assert response.json()["error"]["code"] == "duplicate_product"


def test_an_inactive_city_is_refused(client, watch, thies):
    thies.is_active = False
    thies.save()

    response = client.post(URL, _payload(thies, (watch, 1)), format="json")

    assert response.json()["error"]["code"] == "unknown_city"


@pytest.mark.parametrize("missing", ["name", "phone", "address", "landmark"])
def test_dec67_mandatory_customer_fields(client, watch, dakar, missing):
    payload = _payload(dakar, (watch, 1))
    del payload["customer"][missing]

    response = client.post(URL, payload, format="json")

    assert response.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"status": SellerProfile.Status.PENDING_REVIEW}, "account_pending_review"),
        ({"status": SellerProfile.Status.SUSPENDED}, "account_suspended"),
    ],
)
def test_dec75_dec80_accounts_that_cannot_order(client, watch, dakar, change, reason):
    for key, value in change.items():
        setattr(client.seller, key, value)
    client.seller.save()

    response = client.post(URL, _payload(dakar, (watch, 1)), format="json")

    assert response.status_code == 403
    assert response.json()["error"]["details"]["reason"] == reason
    assert Order.objects.count() == 0


def test_dec70_after_the_grace_period_ordering_is_blocked(client, watch, dakar):
    from datetime import timedelta

    from django.utils import timezone

    subscription = client.seller.subscriptions.get()
    subscription.ends_at = timezone.now() - timedelta(days=4)
    subscription.starts_at = subscription.ends_at - timedelta(days=30)
    subscription.save()

    response = client.post(URL, _payload(dakar, (watch, 1)), format="json")

    assert response.json()["error"]["details"]["reason"] == "subscription_expired"


def test_idempotency_a_double_submission_creates_one_order(client, watch, dakar):
    """Suite « idempotence financière » : même clé → une seule commande, un seul effet."""
    key = str(uuid.uuid4())
    first = client.post(URL, _payload(dakar, (watch, 2)), format="json", HTTP_IDEMPOTENCY_KEY=key)
    second = client.post(URL, _payload(dakar, (watch, 2)), format="json", HTTP_IDEMPOTENCY_KEY=key)

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    assert Order.objects.count() == 1
    watch.refresh_from_db()
    assert watch.stock_available == 3  # réservé une seule fois


def test_an_invalid_idempotency_key_is_refused(client, watch, dakar):
    response = client.post(
        URL, _payload(dakar, (watch, 1)), format="json", HTTP_IDEMPOTENCY_KEY="pas-une-clé"
    )

    assert response.json()["error"]["code"] == "invalid_idempotency_key"


def test_delivery_cities_list_dakar_first_with_fees(client, dakar, thies):
    cities = client.get("/api/v1/seller/delivery-cities").json()

    by_name = {c["name"]: (c["is_dakar"], c["zone"], c["transport_fee_xof"]) for c in cities}
    assert by_name["Plateau"] == (True, 1, 1_500)
    assert by_name["Dakar"] == (True, 5, 2_500)
    assert by_name["Thiès"] == (False, 0, 2_500)
    assert cities[-1]["name"] == "Thiès"  # Dakar d'abord


def test_dec110_the_seller_must_confirm_having_called_the_client(client, watch, dakar):
    payload = _payload(dakar, (watch, 1))
    payload["client_confirmed"] = False

    refused = client.post(URL, payload, format="json")
    missing = client.post(
        URL, {k: v for k, v in payload.items() if k != "client_confirmed"}, format="json"
    )

    assert refused.json()["error"]["code"] == "client_confirmation_required"
    assert missing.status_code == 400
    assert not Order.objects.exists()
    watch.refresh_from_db()
    assert watch.stock_available == 5  # rien n'est réservé


def test_dec110_the_confirmation_date_is_recorded(client, watch, dakar):
    body = client.post(URL, _payload(dakar, (watch, 1)), format="json").json()

    order = Order.objects.get(public_id=body["id"])
    assert order.client_confirmed_at is not None
    assert body["client_confirmed_at"] is not None


def test_dec119_a_trial_seller_places_one_order_then_must_subscribe(
    make_seller, seller_client, watch, dakar, admin_user
):
    """Essai gratuit : une vente (commission versée comme d'habitude), puis abonnement requis."""
    from django.utils import timezone

    seller = make_seller()
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by, seller.reviewed_at = admin_user, timezone.now()
    seller.save()
    client = seller_client(seller)
    watch.commission_xof = 4_000  # niveau 1 : commission < 10 000
    watch.visible_in_trial = True  # DEC-137
    watch.save()

    first = client.post(URL, _payload(dakar, (watch, 1)), format="json")
    second = client.post(URL, _payload(dakar, (watch, 1)), format="json")

    assert first.status_code == 201
    assert first.json()["totals"]["expected_commission_xof"] == 4_000
    assert second.status_code == 403
    assert second.json()["error"]["details"] == {"reason": "trial_used"}
    assert Order.objects.filter(seller=seller).count() == 1


def test_dec129_after_cancelling_the_trial_order_the_seller_can_order_again(
    make_seller, seller_client, watch, dakar, admin_user
):
    from django.utils import timezone

    seller = make_seller()
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by, seller.reviewed_at = admin_user, timezone.now()
    seller.save()
    client = seller_client(seller)
    watch.commission_xof = 4_000
    watch.visible_in_trial = True
    watch.save()

    first = client.post(URL, _payload(dakar, (watch, 1)), format="json")
    cancel = client.post(f"{URL}/{first.json()['id']}/cancel")
    second = client.post(URL, _payload(dakar, (watch, 1)), format="json")
    third = client.post(URL, _payload(dakar, (watch, 1)), format="json")

    assert (first.status_code, cancel.status_code) == (201, 200)
    assert second.status_code == 201  # l'essai est rendu après l'annulation
    assert third.status_code == 403  # puis consommé par la nouvelle commande
    assert third.json()["error"]["details"] == {"reason": "trial_used"}


def test_dec137_a_trial_seller_cannot_order_a_product_not_ticked_for_the_trial(
    make_seller, seller_client, watch, dakar, admin_user
):
    from django.utils import timezone

    seller = make_seller()
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by, seller.reviewed_at = admin_user, timezone.now()
    seller.save()
    watch.commission_xof = 4_000
    watch.visible_in_trial = False
    watch.save()

    response = seller_client(seller).post(URL, _payload(dakar, (watch, 1)), format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_product"
    assert Order.objects.filter(seller=seller).count() == 0
