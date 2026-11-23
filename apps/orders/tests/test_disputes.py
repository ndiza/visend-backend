"""Litiges (DEC-122) : le vendeur ouvre sur SA commande, l'admin répond et clôt."""

import pytest
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.orders.models import Dispute

SELLER_URL = "/api/v1/seller/disputes"
ADMIN_URL = "/api/v1/admin/disputes"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def _open(client, order, **overrides):
    body = {"order_id": str(order.public_id), "reason": "damaged", "message": "Écran fissuré"}
    body.update(overrides)
    return client.post(SELLER_URL, body, format="json")


@pytest.mark.django_db
def test_dec122_the_seller_opens_a_dispute_and_the_admin_closes_it(
    seller, make_order, seller_client, admin
):
    order = make_order()
    client = seller_client(seller)

    opened = _open(client, order)
    assert opened.status_code == 201
    assert opened.json()["status"] == "open"
    assert opened.json()["reason_label"] == "Produit abîmé ou défectueux"

    queue = admin.get(f"{ADMIN_URL}?status=open").json()
    assert [d["order_code"] for d in queue] == [order.code]
    closed = admin.post(
        f"{ADMIN_URL}/{queue[0]['id']}/close",
        {"status": "resolved", "response": "Produit remplacé."},
        format="json",
    )
    assert closed.json()["status"] == "resolved"

    mine = client.get(SELLER_URL).json()
    assert mine[0]["admin_response"] == "Produit remplacé."
    assert set(AuditEvent.objects.values_list("action", flat=True)) >= {
        "dispute.opened",
        "dispute.closed",
    }
    titles = [n["title"] for n in client.get("/api/v1/seller/notifications").json()]
    assert f"Litige sur la commande {order.code} : résolu" in titles


@pytest.mark.django_db
def test_isolation_another_sellers_order_is_not_found(
    seller, make_seller, make_order, seller_client
):
    other_order = make_order(seller=make_seller())

    response = _open(seller_client(seller), other_order)

    assert response.status_code == 404
    assert Dispute.objects.count() == 0


@pytest.mark.django_db
def test_one_open_dispute_per_order_and_a_message_is_required(seller, make_order, seller_client):
    order = make_order()
    client = seller_client(seller)

    assert _open(client, order, message="  ").json()["error"]["code"] == "message_required"
    assert _open(client, order).status_code == 201
    assert _open(client, order).json()["error"]["code"] == "dispute_already_open"


@pytest.mark.django_db
def test_only_admins_close_and_only_once(seller, make_order, seller_client, admin):
    dispute_id = _open(seller_client(seller), make_order()).json()["id"]

    as_seller = seller_client(seller).post(
        f"{ADMIN_URL}/{dispute_id}/close", {"status": "resolved", "response": "x"}, format="json"
    )
    assert as_seller.status_code == 403
    admin.post(
        f"{ADMIN_URL}/{dispute_id}/close", {"status": "rejected", "response": "Non"}, format="json"
    )
    again = admin.post(
        f"{ADMIN_URL}/{dispute_id}/close", {"status": "resolved", "response": "Oui"}, format="json"
    )
    assert again.json()["error"]["code"] == "dispute_closed"
