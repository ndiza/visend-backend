"""DEC-161, DEC-165 (1) : changement de niveau en cours de période.

Remplace l'ancienne règle DEC-130 (prorata). Toute montée ou descente paie désormais le
prix plein du niveau choisi, pour un mois à partir de la confirmation du paiement (en ligne)
ou de l'activation (admin). Les jours restants de l'ancien niveau, et tout mois déjà payé
d'avance au même niveau, sont perdus (statut `replaced`, DEC-165-1). Plus aucun prorata,
plus d'option admin « Montée de niveau » (voir `test_admin_subscriptions.py`).
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.subscriptions.models import SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.periods import quote
from apps.subscriptions.selectors import catalog_access_for
from apps.subscriptions.tests.test_online_payment import _notify, _paid, _start, online  # noqa: F401

OPTIONS = "/api/v1/seller/subscriptions/options"


def _past_commitment(seller, subscribe):
    now = timezone.now()
    subscribe(
        seller,
        2,
        starts_at=now - timedelta(days=130),
        ends_at=now - timedelta(days=100),
        status="expired",
    )


# --- Devis : plus de montant au prorata --------------------------------------------------------


@pytest.mark.django_db
def test_quotes_for_a_seller_at_level_2_are_always_the_full_monthly_price(
    approved_seller, subscribe
):
    _past_commitment(approved_seller, subscribe)
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=15)
    )
    plans = {p.level: p for p in SubscriptionPlan.objects.all()}

    lower, same, higher = (quote(approved_seller, plans[lvl], now) for lvl in (1, 2, 3))

    assert (lower.kind, lower.amount_due_xof, lower.starts_at) == ("downgrade", 9_900, now)
    assert (same.kind, same.amount_due_xof, same.starts_at) == ("renew", 14_900, current.ends_at)
    assert (higher.kind, higher.amount_due_xof, higher.starts_at) == ("upgrade", 19_900, now)


@pytest.mark.django_db
def test_without_a_live_subscription_every_level_is_a_full_month(approved_seller, subscribe):
    now = timezone.now()
    subscribe(
        approved_seller,
        2,
        starts_at=now - timedelta(days=40),
        ends_at=now - timedelta(days=10),
        status="expired",
    )

    offer = quote(approved_seller, SubscriptionPlan.objects.get(level=3), now)

    assert (offer.kind, offer.amount_due_xof) == ("new", 19_900)


@pytest.mark.django_db
def test_the_options_endpoint_never_shows_a_partial_amount(
    approved_seller, subscribe, seller_client
):
    _past_commitment(approved_seller, subscribe)
    subscribe(approved_seller, 2)

    rows = seller_client(approved_seller).get(OPTIONS).json()

    prices = {p.level: p.price_xof for p in SubscriptionPlan.objects.all()}
    assert [r["kind"] for r in rows] == ["downgrade", "renew", "upgrade", "upgrade"]
    for row in rows:
        assert row["amount_due_xof"] == prices[row["level"]]


# --- Paiement en ligne : prix plein, effet immédiat --------------------------------------------


@pytest.mark.django_db
def test_an_online_upgrade_pays_the_full_price_and_switches_now(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    current = subscribe(approved_seller, 2)

    assert _start(seller_client, approved_seller, level=3).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert payment.amount_xof == SubscriptionPlan.objects.get(level=3).price_xof
    assert online["amount_xof"] == payment.amount_xof  # jamais un prorata

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof))

    upgraded = payment.subscription
    upgraded.refresh_from_db()
    assert upgraded.status == "active"
    current.refresh_from_db()
    assert current.status == "replaced"  # les jours restants sont perdus
    access = catalog_access_for(approved_seller)
    assert (access.level, access.unlimited) == (3, True)


@pytest.mark.django_db
def test_an_online_downgrade_also_switches_now_at_the_full_price(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    _past_commitment(approved_seller, subscribe)
    current = subscribe(approved_seller, 3)

    assert _start(seller_client, approved_seller, level=1).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert payment.amount_xof == 9_900

    _notify(_paid(payment.provider_reference, amount=9_900))

    lower = payment.subscription
    lower.refresh_from_db()
    assert lower.starts_at <= timezone.now()
    current.refresh_from_db()
    assert current.status == "replaced"
    assert catalog_access_for(approved_seller).level == 1  # tout de suite, pas à l'échéance


# --- Relecture D : effet réel sur le catalogue (DEC-21/DEC-23), pas seulement sur l'accès -------


@pytest.mark.django_db
def test_D_after_an_immediate_downgrade_a_level_3_product_is_hidden_and_unorderable(
    approved_seller,
    subscribe,
    seller_client,
    dakar,
    online,  # noqa: F811
):
    """Une descente immédiate (DEC-161) doit vraiment retirer, via l'API, les produits dont la
    commission dépasse le nouveau seuil (DEC-136) : liste vendeur et création de commande."""
    from apps.catalog.models import Product

    _past_commitment(approved_seller, subscribe)
    subscribe(approved_seller, 3)
    product = Product.objects.create(
        name="Produit niveau 3",
        description="Description",
        price_xof=50_000,
        commission_xof=12_000,  # visible seulement à partir du niveau 3 (seuil niveau 1 : 10 000)
        stock_available=5,
        status=Product.Status.PUBLISHED,
        visible_in_trial=True,
    )
    client = seller_client(approved_seller)
    before = client.get("/api/v1/seller/products").json()
    assert str(product.public_id) in {item["id"] for item in before["results"]}

    assert _start(seller_client, approved_seller, level=1).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    _notify(_paid(payment.provider_reference, amount=9_900))
    assert catalog_access_for(approved_seller).level == 1

    after = client.get("/api/v1/seller/products").json()
    assert str(product.public_id) not in {item["id"] for item in after["results"]}

    order_response = client.post(
        "/api/v1/seller/orders",
        {
            "items": [{"product_id": str(product.public_id), "quantity": 1}],
            "customer": {
                "name": "Awa Diop",
                "phone": "+221770000001",
                "address": "Médina, rue 11",
                "landmark": "Près de la mosquée",
            },
            "delivery_city_id": dakar.id,
            "client_confirmed": True,
        },
        format="json",
    )

    assert order_response.status_code == 400
    assert order_response.json()["error"]["code"] == "unknown_product"
