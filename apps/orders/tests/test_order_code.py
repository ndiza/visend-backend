"""Code de commande lisible (DEC-98), imprimé sur l'étiquette au nom de VISEND."""

import re

from rest_framework.test import APIClient

from apps.orders.models import CODE_ALPHABET

CODE = re.compile(rf"^VS-[{CODE_ALPHABET}]{{6}}$")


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
    short = order.code[3:].lower()  # tapé sans « VS- », en minuscules

    mine = seller_client(seller).get(f"/api/v1/seller/orders?search={short}").json()["results"]
    admin = APIClient()
    admin.force_login(admin_user)
    found = admin.get(f"/api/v1/admin/orders?search={order.code}").json()["results"]

    assert [o["code"] for o in mine] == [order.code]
    assert [o["code"] for o in found] == [order.code]
