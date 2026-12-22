"""Code de commande lisible (DEC-98), préfixe « AD- » pour les nouvelles commandes (DEC-185)."""

import re

from rest_framework.test import APIClient

from apps.orders.models import CODE_ALPHABET

CODE = re.compile(rf"^AD-[{CODE_ALPHABET}]{{6}}$")


def test_every_order_gets_a_distinct_readable_code(make_order):
    codes = {make_order().code for _ in range(30)}

    assert len(codes) == 30
    assert all(CODE.match(c) for c in codes)
    assert not any(ch in c[3:] for c in codes for ch in "01OIL")  # lisible sans confusion


def test_the_code_is_shown_and_searchable_by_the_seller_and_the_admin(
    make_order, seller, admin_user, seller_client
):
    order = make_order()
    make_order(customer_name="Autre client")
    short = order.code[3:].lower()  # tapé sans « AD- », en minuscules

    mine = seller_client(seller).get(f"/api/v1/seller/orders?search={short}").json()["results"]
    admin = APIClient()
    admin.force_login(admin_user)
    found = admin.get(f"/api/v1/admin/orders?search={order.code}").json()["results"]

    assert [o["code"] for o in mine] == [order.code]
    assert [o["code"] for o in found] == [order.code]


def test_an_old_vs_code_is_still_found_with_or_without_its_prefix(
    make_order, seller, admin_user, seller_client
):
    """DEC-185 : les commandes d'avant gardent « VS- » et restent trouvables."""
    from apps.orders.models import Order

    order = make_order()
    Order.objects.filter(pk=order.pk).update(code="VS-7K2M9P")
    admin = APIClient()
    admin.force_login(admin_user)

    for search in ("VS-7K2M9P", "vs7k2m9p", "7K2M9P"):
        mine = seller_client(seller).get(f"/api/v1/seller/orders?search={search}").json()
        found = admin.get(f"/api/v1/admin/orders?search={search}").json()
        assert [o["code"] for o in mine["results"]] == ["VS-7K2M9P"]
        assert [o["code"] for o in found["results"]] == ["VS-7K2M9P"]


def test_strip_order_code_prefix_accepts_both_prefixes():
    from apps.orders.models import strip_order_code_prefix

    assert strip_order_code_prefix("ad-7k2m") == "7K2M"
    assert strip_order_code_prefix("VS7K2M") == "7K2M"
    assert strip_order_code_prefix("7k2m") == "7K2M"
