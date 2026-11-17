"""Accueil vendeur (SC-11) : nombre de commandes par étape."""

from apps.orders.models import Order

URL = "/api/v1/seller/orders/summary"
S = Order.Status


def test_counts_only_my_orders_by_step_in_workflow_order(
    seller, make_seller, make_order, seller_client
):
    make_order(status=S.SHIPPING)
    make_order(status=S.NEW)
    make_order(status=S.NEW)
    make_order(seller=make_seller(), status=S.NEW)  # un autre vendeur : jamais compté

    data = seller_client(seller).get(URL).json()

    assert data == [
        {"status": "new", "label": S.NEW.label, "count": 2},
        {"status": "shipping", "label": S.SHIPPING.label, "count": 1},
    ]


def test_no_orders_gives_an_empty_list(seller, seller_client):
    assert seller_client(seller).get(URL).json() == []


def test_an_admin_or_visitor_cannot_read_it(admin_user):
    from rest_framework.test import APIClient

    assert APIClient().get(URL).status_code == 403
    client = APIClient()
    client.force_login(admin_user)
    assert client.get(URL).status_code == 403
