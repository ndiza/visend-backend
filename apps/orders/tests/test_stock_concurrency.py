"""Suite « idempotence financière » : test de concurrence sur le stock (testing-strategy §4).

Deux vendeurs commandent en même temps la dernière unité : une seule commande passe, le stock
ne devient jamais négatif. Ce test utilise de vraies transactions PostgreSQL concurrentes.
"""

import threading

import pytest
from django.db import connection

from apps.catalog.models import Product
from apps.orders.models import Order
from apps.orders.services import CustomerInfo, OrderError, OrderLineRequest, create_order


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_two_sellers_cannot_both_get_the_last_unit(make_ordering_seller, dakar):
    product = Product.objects.create(
        name="Dernière montre",
        description="d",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=1,
        status="published",
    )
    sellers = [make_ordering_seller(level=1), make_ordering_seller(level=1)]
    barrier = threading.Barrier(len(sellers))
    outcomes = []

    def order_last_unit(seller):
        try:
            barrier.wait()
            create_order(
                seller=seller,
                lines=[OrderLineRequest(product.public_id, 1)],
                customer=CustomerInfo("Client", "+221770000001", "Adresse", "Repère"),
                delivery_city_id=dakar.id,
                client_confirmed=True,
            )
            outcomes.append("created")
        except OrderError as exc:
            outcomes.append(exc.code)
        finally:
            connection.close()

    threads = [threading.Thread(target=order_last_unit, args=(s,)) for s in sellers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    product.refresh_from_db()
    assert sorted(outcomes) == ["created", "insufficient_stock"]
    assert product.stock_available == 0
    assert Order.objects.count() == 1
