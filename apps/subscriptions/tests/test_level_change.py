"""DEC-168 (reprend DEC-130 ; remplace DEC-161 et le point (1) de DEC-165) : changement de
niveau en cours de période, comme les abonnements Claude d'Anthropic.

- Monter prend effet tout de suite, jusqu'à la même échéance ; le vendeur paie seulement la
  différence de prix mensuel pour le temps restant (prorata, arrondi au franc supérieur). Si un
  mois est déjà payé d'avance, la montée l'absorbe aussi (différence due jusqu'à la fin de cette
  avance, sans qu'elle soit perdue).
- Descendre prend effet à la fin de la période déjà payée (le niveau actuel est gardé jusque-là,
  jamais de jours perdus).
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


# --- Devis : prorata pour une montée, prix plein sinon ----------------------------------------


@pytest.mark.django_db
def test_quotes_for_a_seller_at_level_2_show_a_prorated_upgrade_and_a_full_price_downgrade(
    approved_seller, subscribe
):
    _past_commitment(approved_seller, subscribe)
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=15)
    )
    plans = {p.level: p for p in SubscriptionPlan.objects.all()}

    lower, same, higher = (quote(approved_seller, plans[lvl], now) for lvl in (1, 2, 3))

    assert (lower.kind, lower.amount_due_xof, lower.starts_at) == (
        "downgrade",
        9_900,
        current.ends_at,
    )
    assert (same.kind, same.amount_due_xof, same.starts_at) == ("renew", 14_900, current.ends_at)
    assert higher.kind == "upgrade"
    assert 0 < higher.amount_due_xof < 19_900  # jamais le prix plein
    assert higher.starts_at == now and higher.ends_at == current.ends_at  # même échéance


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
def test_the_options_endpoint_shows_the_prorated_upgrade_amount(
    approved_seller, subscribe, seller_client
):
    _past_commitment(approved_seller, subscribe)
    subscribe(approved_seller, 2)

    rows = seller_client(approved_seller).get(OPTIONS).json()

    prices = {p.level: p.price_xof for p in SubscriptionPlan.objects.all()}
    assert [r["kind"] for r in rows] == ["downgrade", "renew", "upgrade", "upgrade"]
    for row in rows:
        if row["kind"] == "upgrade":
            assert 0 < row["amount_due_xof"] < prices[row["level"]]
        else:
            assert row["amount_due_xof"] == prices[row["level"]]


@pytest.mark.django_db
def test_dec178_options_show_the_moneyfusion_fee_but_not_other_providers(
    approved_seller, subscribe, seller_client, settings
):
    """DEC-178 : ``payment_fee_xof``/``total_to_pay_xof`` reflètent le prestataire actif —
    seul MoneyFusion facture des frais ; les autres (SasPay, Bictorys) à 0, total = montant dû."""
    from apps.integrations import moneyfusion

    subscribe(approved_seller, 2)

    settings.PAYMENT_PROVIDER = "bictorys"
    rows = seller_client(approved_seller).get(OPTIONS).json()
    assert rows
    assert all(r["payment_fee_xof"] == 0 for r in rows)
    assert all(r["total_to_pay_xof"] == r["amount_due_xof"] for r in rows)

    settings.PAYMENT_PROVIDER = "moneyfusion"
    settings.MONEYFUSION_API_URL = "https://pay.moneyfusion.net/api/v1/marchand-test/money"
    rows = seller_client(approved_seller).get(OPTIONS).json()
    for row in rows:
        expected_total = moneyfusion.total_with_fee_xof(row["amount_due_xof"])
        assert row["total_to_pay_xof"] == expected_total
        assert row["payment_fee_xof"] == expected_total - row["amount_due_xof"]
        assert row["payment_fee_xof"] > 0


# --- Paiement en ligne : montée immédiate au prorata, descente différée -----------------------


@pytest.mark.django_db
def test_an_online_upgrade_pays_only_the_difference_and_switches_now(
    approved_seller,
    subscribe,
    seller_client,
    online,  # noqa: F811
):
    current = subscribe(approved_seller, 2)

    assert _start(seller_client, approved_seller, level=3).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    assert 0 < payment.amount_xof < SubscriptionPlan.objects.get(level=3).price_xof
    assert online["amount_xof"] == payment.amount_xof  # jamais le prix plein envoyé au prestataire

    _notify(_paid(payment.provider_reference, amount=payment.amount_xof))

    upgraded = payment.subscription
    upgraded.refresh_from_db()
    assert upgraded.status == "active"
    assert upgraded.ends_at == current.ends_at  # même échéance, rien perdu
    current.refresh_from_db()
    assert current.status == "replaced"  # absorbée dans la nouvelle période, pas perdue
    access = catalog_access_for(approved_seller)
    assert (access.level, access.unlimited) == (3, True)


@pytest.mark.django_db
def test_an_online_downgrade_keeps_the_current_level_until_the_due_date(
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
    assert lower.starts_at == current.ends_at  # pas tout de suite : à la fin du niveau payé
    current.refresh_from_db()
    # Comme un renouvellement (DEC-124) : la période en cours passe « expired » dès qu'une
    # suivante est créée, même si elle démarre dans le futur. Elle garde son historique de
    # paiement, n'est jamais « replaced » (rien n'est remplacé ni perdu, DEC-168).
    assert current.status == "expired"
    assert catalog_access_for(approved_seller).level == 3  # niveau 3 gardé jusqu'à l'échéance
    assert catalog_access_for(approved_seller, current.ends_at + timedelta(seconds=1)).level == 1


# --- Relecture D : effet réel sur le catalogue (DEC-21/DEC-23), pas seulement sur l'accès -------


@pytest.mark.django_db
def test_D_after_an_immediate_upgrade_a_level_3_product_becomes_orderable_right_away(
    approved_seller,
    subscribe,
    seller_client,
    dakar,
    online,  # noqa: F811
):
    """Une montée immédiate (DEC-168) doit vraiment ouvrir, via l'API, les produits dont la
    commission est couverte par le nouveau seuil (DEC-136) : liste vendeur et création de
    commande, sans attendre le renouvellement."""
    from apps.catalog.models import Product

    subscribe(approved_seller, 1)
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
    assert str(product.public_id) not in {item["id"] for item in before["results"]}

    assert _start(seller_client, approved_seller, level=3).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    _notify(_paid(payment.provider_reference, amount=payment.amount_xof))
    assert catalog_access_for(approved_seller).level == 3

    after = client.get("/api/v1/seller/products").json()
    assert str(product.public_id) in {item["id"] for item in after["results"]}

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

    assert order_response.status_code == 201


@pytest.mark.django_db
def test_D_a_downgrade_keeps_a_level_3_product_orderable_until_the_due_date(
    approved_seller,
    subscribe,
    seller_client,
    dakar,
    online,  # noqa: F811
):
    """DEC-168 : une descente ne doit rien retirer avant l'échéance payée (plus de jours
    perdus) : le catalogue du niveau actuel reste ouvert tant que la nouvelle période (au
    niveau inférieur) n'a pas commencé."""
    from apps.catalog.models import Product

    _past_commitment(approved_seller, subscribe)
    current = subscribe(approved_seller, 3)
    product = Product.objects.create(
        name="Produit niveau 3",
        description="Description",
        price_xof=50_000,
        commission_xof=12_000,
        stock_available=5,
        status=Product.Status.PUBLISHED,
        visible_in_trial=True,
    )
    client = seller_client(approved_seller)

    assert _start(seller_client, approved_seller, level=1).status_code == 201
    payment = SubscriptionPayment.objects.get(provider="bictorys")
    _notify(_paid(payment.provider_reference, amount=9_900))

    after = client.get("/api/v1/seller/products").json()
    assert str(product.public_id) in {item["id"] for item in after["results"]}  # gardé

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
    assert order_response.status_code == 201
    assert catalog_access_for(approved_seller, current.ends_at + timedelta(seconds=1)).level == 1
