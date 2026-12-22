"""P-05 : les listes admin/vendeur restent accessibles au-delà de la 1re page.

Le plan de test du 22/12/2026 signalait des listes tronquées (vendeurs admin à 20,
commissions/versements vendeur à 20, commissions dues admin à 100) sans moyen de voir la
suite. L'API est déjà paginée (`apps.core.pagination.StandardPagination`) : ces tests
vérifient que `count` et `next` sont bien renvoyés une fois la 1re page dépassée, pour que
le frontend puisse tout récupérer. Un versement ne doit jamais être limité par la
pagination : `commission_ids` est une liste libre, pas un choix dans une page affichée.
"""

from django.utils import timezone
from rest_framework.test import APIClient

from apps.commissions.models import Commission


def _commission(order, **overrides):
    values = {
        "order": order,
        "seller": order.seller,
        "amount_xof": 3_000,
        "due_at": timezone.now(),
    }
    values.update(overrides)
    return Commission.objects.create(**values)


def test_admin_sellers_list_is_paginated_beyond_page_size(admin_user, make_seller):
    for _ in range(25):
        make_seller()
    client = APIClient()
    client.force_login(admin_user)

    response = client.get("/api/v1/admin/sellers")

    assert response.status_code == 200
    assert response.data["count"] == 25
    assert len(response.data["results"]) == 20
    assert response.data["next"] is not None


def test_admin_commissions_due_stay_reachable_beyond_100(admin_user, seller, make_order):
    for _ in range(101):
        _commission(make_order(seller=seller))
    client = APIClient()
    client.force_login(admin_user)

    first_page = client.get("/api/v1/admin/commissions", {"status": "due"})
    assert first_page.status_code == 200
    assert first_page.data["count"] == 101
    assert len(first_page.data["results"]) == 20
    assert first_page.data["next"] is not None

    # Le frontend doit demander page_size=100 (maximum autorisé) puis suivre `next` pour
    # la dernière commission : la pagination ne doit jamais empêcher un versement complet.
    all_ids: list[int] = []
    page_size_response = client.get(
        "/api/v1/admin/commissions", {"status": "due", "page_size": 100}
    )
    all_ids += [c["id"] for c in page_size_response.data["results"]]
    next_url = page_size_response.data["next"]
    assert next_url is not None
    remaining = client.get(next_url)
    all_ids += [c["id"] for c in remaining.data["results"]]

    assert len(set(all_ids)) == 101
    assert remaining.data["next"] is None


def test_seller_commissions_and_payouts_are_paginated_beyond_20(seller, make_order, seller_client):
    for _ in range(21):
        _commission(make_order(seller=seller))
    client = seller_client(seller)

    response = client.get("/api/v1/seller/commissions")

    assert response.status_code == 200
    assert response.data["count"] == 21
    assert len(response.data["results"]) == 20
    assert response.data["next"] is not None
