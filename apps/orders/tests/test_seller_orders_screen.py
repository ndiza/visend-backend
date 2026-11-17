"""Mes commandes (SC-15) et détail d'une commande (SC-16) vus par le vendeur."""

from datetime import UTC, datetime

from apps.commissions.models import Commission
from apps.orders.models import Order, OrderStatusEvent

URL = "/api/v1/seller/orders"
S = Order.Status


def _names(response):
    return sorted(o["customer"]["name"] for o in response.json()["results"])


def test_search_by_customer_name_or_part_of_the_phone(
    seller, make_seller, make_order, seller_client
):
    make_order(customer_name="Fatou Sall", customer_phone="+221761234567")
    make_order(customer_name="Moussa Ndiaye", customer_phone="+221770000002")
    make_order(seller=make_seller(), customer_name="Fatou Diop")  # autre vendeur : invisible
    client = seller_client(seller)

    assert _names(client.get(f"{URL}?search=fatou")) == ["Fatou Sall"]
    assert _names(client.get(f"{URL}?search=4567")) == ["Fatou Sall"]
    assert _names(client.get(f"{URL}?search=77 000 00 02")) == ["Moussa Ndiaye"]
    assert _names(client.get(f"{URL}?search=12")) == []  # moins de 4 chiffres : nom seulement


def test_history_gives_the_label_of_each_step(seller, make_order, seller_client):
    order = make_order(status=S.DELIVERED)
    OrderStatusEvent.objects.create(order=order, from_status="", to_status=S.NEW)
    OrderStatusEvent.objects.create(order=order, from_status=S.SHIPPING, to_status=S.DELIVERED)

    history = seller_client(seller).get(f"{URL}/{order.public_id}").json()["history"]

    assert [h["label"] for h in history] == ["Nouvelle", "Livrée, en attente de remise"]


def test_commission_appears_once_created_with_its_due_date(seller, make_order, seller_client):
    waiting = make_order(status=S.SHIPPING)
    paid = make_order(status=S.PAID)
    Commission.objects.create(
        order=paid,
        seller=seller,
        amount_xof=6_000,
        deducted_xof=1_000,
        due_at=datetime(2026, 11, 20, 15, tzinfo=UTC),
    )
    client = seller_client(seller)

    assert client.get(f"{URL}/{waiting.public_id}").json()["commission"] is None
    body = client.get(f"{URL}/{paid.public_id}").json()["commission"]
    assert body["amount_xof"] == 6_000
    assert body["net_xof"] == 5_000
    assert body["due_at"].startswith("2026-11-20T15:00")
    assert body["status_label"] == "Due"
