"""Cloche de notifications du vendeur : lue dans le journal, isolée par vendeur."""

import pytest
from rest_framework.test import APIClient

from apps.audit.services import record
from apps.commissions.models import Payout

URL = "/api/v1/seller/notifications"


@pytest.mark.django_db
def test_the_seller_sees_their_own_events_only(
    seller, make_seller, make_order, admin_user, seller_client
):
    mine = make_order()
    other_seller = make_seller()
    other = make_order(seller=other_seller)
    record(
        admin_user,
        "order.transition",
        mine,
        before={"status": "new"},
        after={"status": "confirmed"},
    )
    record(admin_user, "order.transition", other, after={"status": "confirmed"})
    record(admin_user, "order.items_missing", mine, after={"status": "awaiting_seller"})
    record(admin_user, "subscription.activated", seller, after={"level": 3})
    record(admin_user, "subscription.activated", other_seller, after={"level": 4})

    rows = seller_client(seller).get(URL).json()

    titles = [row["title"] for row in rows]
    assert titles[0] == "Abonnement Niveau 3 activé"  # plus récent d'abord
    assert f"Commande {mine.code} : un produit manque, votre choix est attendu" in titles
    assert any(t.startswith(f"Commande {mine.code} : ") for t in titles)
    # Isolation : rien de l'autre vendeur.
    assert not any(other.code in t for t in titles)
    assert "Abonnement Niveau 4 activé" not in titles
    order_rows = [row for row in rows if row["kind"] == "order"]
    assert all(row["link"] == f"/app/commandes/{mine.public_id}" for row in order_rows)


@pytest.mark.django_db
def test_p08_quick_settled_notifies_the_seller_like_other_steps(
    seller, make_order, admin_user, seller_client
):
    """B2 (rapport vendeur) : « Livrée et payée » (DEC-183) doit prévenir le vendeur."""
    mine = make_order()
    record(
        admin_user,
        "order.quick_settled",
        mine,
        before={"status": "shipping"},
        after={"status": "paid"},
    )

    rows = seller_client(seller).get(URL).json()

    assert rows[0]["title"] == f"Commande {mine.code} : livrée et payée"
    assert rows[0]["link"] == f"/app/commandes/{mine.public_id}"


@pytest.mark.django_db
def test_payout_events_carry_the_amount(seller, admin_user, seller_client):
    payout = Payout.objects.create(
        seller=seller,
        amount_xof=12_000,
        provider="manual",
        payout_wallet="wave",
        payout_phone="+221770000001",
        approved_by=admin_user,
    )
    record(admin_user, "payout.succeeded", payout, after={"amount_xof": 12_000, "reference": "X"})

    rows = seller_client(seller).get(URL).json()

    assert rows == [
        {
            "id": rows[0]["id"],
            "kind": "payout",
            "title": "Versement envoyé",
            "link": "/app/commissions",
            "amount_xof": 12_000,
            "created_at": rows[0]["created_at"],
        }
    ]


@pytest.mark.django_db
def test_notifications_are_for_sellers_only(admin_user):
    assert APIClient().get(URL).status_code == 403
    client = APIClient()
    client.force_login(admin_user)
    assert client.get(URL).status_code == 403
