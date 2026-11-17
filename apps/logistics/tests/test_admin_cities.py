"""Grille des villes (SC-40, DEC-54) : écran admin et import du modèle CSV."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.logistics.models import DeliveryCity

URL = "/api/v1/admin/cities"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def test_add_and_change_a_fee_are_logged(admin, admin_user):
    city = admin.post(URL, {"name": "Kaolack", "transport_fee_xof": 3_000}, format="json").json()
    admin.patch(f"{URL}/{city['id']}", {"transport_fee_xof": 3_500}, format="json")

    event = AuditEvent.objects.get(action="city.updated")
    assert (event.actor, event.before, event.after) == (
        admin_user,
        {"transport_fee_xof": 3_000},
        {"transport_fee_xof": 3_500},
    )
    labels = [e["label"] for e in admin.get(f"{URL}/{city['id']}/journal").json()]
    assert labels == ["Ville ajoutée", "Ville modifiée"]


def test_dakar_is_always_free(admin, dakar):
    refused = admin.patch(f"{URL}/{dakar.id}", {"transport_fee_xof": 500}, format="json")

    assert refused.status_code == 400
    dakar.refresh_from_db()
    assert dakar.transport_fee_xof == 0


def test_a_fee_change_does_not_touch_existing_orders(admin, make_order, thies):
    order = make_order(delivery_city=thies, is_dakar=False, transport_fee_xof=2_500)
    admin.patch(f"{URL}/{thies.id}", {"transport_fee_xof": 4_000}, format="json")

    order.refresh_from_db()
    assert order.transport_fee_xof == 2_500


def test_cities_are_deactivated_not_deleted(admin, thies):
    assert admin.delete(f"{URL}/{thies.id}").status_code == 405
    admin.patch(f"{URL}/{thies.id}", {"is_active": False}, format="json")

    assert DeliveryCity.objects.get(pk=thies.id).is_active is False


def test_duplicate_city_is_refused(admin, thies):
    assert (
        admin.post(URL, {"name": "Thiès", "transport_fee_xof": 1}, format="json").status_code == 400
    )


def _csv(tmp_path, body):
    path = tmp_path / "grille.csv"
    path.write_text(
        "ville;dans_dakar;tarif_transport_xof;active;remarque\n" + body, encoding="utf-8"
    )
    return str(path)


def test_import_creates_and_updates_with_a_journal_entry(tmp_path, admin_user, thies):
    out = StringIO()
    call_command(
        "import_delivery_cities",
        _csv(tmp_path, "Dakar;oui;0;oui;\nThiès;non;2 800;oui;\nKaolack;non;3500;oui;note\n"),
        admin=admin_user.username,
        stdout=out,
    )

    assert {c.name: c.transport_fee_xof for c in DeliveryCity.objects.all()} == {
        "Dakar": 0,
        "Thiès": 2_800,
        "Kaolack": 3_500,
    }
    assert "2 ont été créées, 1 modifiées" in out.getvalue()
    assert AuditEvent.objects.filter(action__startswith="city.", actor=admin_user).count() == 3


def test_import_dry_run_writes_nothing(tmp_path, admin_user):
    call_command(
        "import_delivery_cities",
        _csv(tmp_path, "Kaolack;non;3500;oui;\n"),
        admin=admin_user.username,
        dry_run=True,
        stdout=StringIO(),
    )

    assert DeliveryCity.objects.count() == 0
    assert AuditEvent.objects.count() == 0


@pytest.mark.parametrize(
    "body",
    ["Kaolack;non;;oui;\n", "Dakar;oui;500;oui;\n", "Kaolack;peut-être;100;oui;\n"],
)
def test_one_bad_line_cancels_the_whole_import(tmp_path, admin_user, body):
    with pytest.raises(CommandError):
        call_command(
            "import_delivery_cities",
            _csv(tmp_path, "Louga;non;3000;oui;\n" + body),
            admin=admin_user.username,
            stdout=StringIO(),
        )

    assert DeliveryCity.objects.count() == 0


def test_the_provided_template_is_rejected_until_fees_are_filled(admin_user):
    """Le modèle livré contient des tarifs vides : l'import refuse tant qu'il n'est pas rempli."""
    from pathlib import Path

    template = Path(__file__).resolve().parents[4] / "docs/operations/grille-transport-modele.csv"
    if not template.exists():
        pytest.skip("modèle hors du conteneur de test")
    with pytest.raises(CommandError, match="tarif manquant"):
        call_command(
            "import_delivery_cities", str(template), admin=admin_user.username, stdout=StringIO()
        )
