"""Lieux et tarifs de livraison (SC-40, DEC-134, DEC-135) : écran admin et import CSV."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.logistics.models import DeliveryCity, DeliveryZone

URL = "/api/v1/admin/cities"
ZONES = "/api/v1/admin/delivery-zones"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def test_add_a_place_and_move_it_to_another_zone_are_logged(admin, admin_user):
    place = admin.post(URL, {"name": "Ouakam Nord", "zone": 4}, format="json").json()
    assert (place["is_dakar"], place["transport_fee_xof"]) == (True, 2_000)
    moved = admin.patch(f"{URL}/{place['id']}", {"zone": 5}, format="json").json()
    assert moved["transport_fee_xof"] == 2_500

    event = AuditEvent.objects.get(action="city.updated")
    assert (event.actor, event.before, event.after) == (admin_user, {"zone_id": 4}, {"zone_id": 5})
    labels = [e["label"] for e in admin.get(f"{URL}/{place['id']}/journal").json()]
    assert labels == ["Ville ajoutée", "Ville modifiée"]


def test_zone_0_is_outside_dakar(admin):
    place = admin.post(URL, {"name": "Kaolack", "zone": 0}, format="json").json()

    assert (place["is_dakar"], place["transport_fee_xof"]) == (False, 2_500)


def test_dec134_the_founder_neighbourhoods_are_in_their_zones(db):
    zones = dict(DeliveryCity.objects.values_list("name", "zone_id"))

    assert (zones["Plateau"], zones["Yoff"], zones["Pikine"], zones["Almadies"]) == (1, 2, 3, 4)
    assert zones["Rufisque"] == 5
    assert dict(DeliveryZone.objects.values_list("number", "fee_xof")) == {
        0: 2_500,
        1: 1_500,
        2: 2_000,
        3: 2_000,
        4: 2_000,
        5: 2_500,
    }


def test_the_admin_changes_a_zone_price_for_new_orders_only(admin, admin_user, make_order, dakar):
    order = make_order(delivery_city=dakar, is_dakar=True, transport_fee_xof=2_500)

    response = admin.patch(f"{ZONES}/5", {"fee_xof": 3_000}, format="json")

    assert response.status_code == 200 and response.json()["fee_xof"] == 3_000
    assert admin.get(URL).json()  # la liste reste lisible
    dakar.refresh_from_db()
    assert dakar.transport_fee_xof == 3_000
    order.refresh_from_db()
    assert order.transport_fee_xof == 2_500  # tarif figé à la création
    event = AuditEvent.objects.get(action="zone.updated")
    assert (event.actor, event.before, event.after) == (
        admin_user,
        {"fee_xof": 2_500},
        {"fee_xof": 3_000},
    )


def test_zone_prices_are_positive_and_admin_only(admin, seller_client, seller):
    assert admin.patch(f"{ZONES}/1", {"fee_xof": 0}, format="json").status_code == 400
    assert [z["label"] for z in admin.get(ZONES).json()] == [
        "Hors de Dakar",
        "Zone 1",
        "Zone 2",
        "Zone 3",
        "Zone 4",
        "Zone 5",
    ]
    assert seller_client(seller).get(ZONES).status_code == 403


def test_cities_are_deactivated_not_deleted(admin, thies):
    assert admin.delete(f"{URL}/{thies.id}").status_code == 405
    admin.patch(f"{URL}/{thies.id}", {"is_active": False}, format="json")

    assert DeliveryCity.objects.get(pk=thies.id).is_active is False


def test_duplicate_city_is_refused(admin, thies):
    assert admin.post(URL, {"name": "Thiès", "zone": 0}, format="json").status_code == 400


def _csv(tmp_path, body):
    path = tmp_path / "grille.csv"
    path.write_text("ville;zone;active;remarque\n" + body, encoding="utf-8")
    return str(path)


def test_import_creates_and_updates_with_a_journal_entry(tmp_path, admin_user, thies):
    out = StringIO()
    call_command(
        "import_delivery_cities",
        _csv(tmp_path, "Ngor Village;4;oui;\nThiès;3;oui;\nKaolack;0;oui;note\n"),
        admin=admin_user.username,
        stdout=out,
    )

    zones = dict(DeliveryCity.objects.values_list("name", "zone_id"))
    assert (zones["Ngor Village"], zones["Thiès"], zones["Kaolack"]) == (4, 3, 0)
    assert "2 ont été créées, 1 modifiées" in out.getvalue()
    assert AuditEvent.objects.filter(action__startswith="city.", actor=admin_user).count() == 3


def test_import_dry_run_writes_nothing(tmp_path, admin_user):
    before = DeliveryCity.objects.count()
    call_command(
        "import_delivery_cities",
        _csv(tmp_path, "Kaolack;0;oui;\n"),
        admin=admin_user.username,
        dry_run=True,
        stdout=StringIO(),
    )

    assert DeliveryCity.objects.count() == before
    assert AuditEvent.objects.count() == 0


@pytest.mark.parametrize(
    "body",
    ["Kaolack;;oui;\n", "Kaolack;9;oui;\n", "Kaolack;0;peut-être;\n"],
)
def test_one_bad_line_cancels_the_whole_import(tmp_path, admin_user, body):
    before = DeliveryCity.objects.count()
    with pytest.raises(CommandError):
        call_command(
            "import_delivery_cities",
            _csv(tmp_path, "Louga;0;oui;\n" + body),
            admin=admin_user.username,
            stdout=StringIO(),
        )

    assert DeliveryCity.objects.count() == before
