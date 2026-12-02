"""« Communiqués ADG » (DEC-150) : écrits par l'admin, lus par tous les vendeurs."""

import pytest
from rest_framework.test import APIClient

from apps.messaging.models import Announcement

ADMIN = "/api/v1/admin/announcements"
SELLER = "/api/v1/seller/announcements"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def test_the_admin_publishes_changes_hides_and_removes_an_announcement(admin):
    created = admin.post(
        ADMIN, {"title": "Nouveaux produits", "body": "Arrivage de montres."}, format="json"
    )
    assert created.status_code == 201
    announcement_id = created.json()["id"]
    assert created.json()["is_active"] is True

    hidden = admin.patch(f"{ADMIN}/{announcement_id}", {"is_active": False}, format="json")
    assert hidden.json()["is_active"] is False
    assert len(admin.get(ADMIN).json()) == 1

    assert admin.delete(f"{ADMIN}/{announcement_id}").status_code == 204
    assert not Announcement.objects.exists()


def test_title_and_text_are_required(admin):
    assert admin.post(ADMIN, {"title": " ", "body": "x"}, format="json").status_code == 400
    assert admin.post(ADMIN, {"title": "x", "body": ""}, format="json").status_code == 400
    assert not Announcement.objects.exists()


def test_the_seller_reads_only_published_announcements_newest_first(seller_client, seller):
    Announcement.objects.create(title="Ancien", body="a")
    Announcement.objects.create(title="Masqué", body="b", is_active=False)
    Announcement.objects.create(title="Récent", body="c")

    data = seller_client(seller).get(SELLER).json()

    assert [row["title"] for row in data] == ["Récent", "Ancien"]
    assert set(data[0]) == {"id", "title", "body", "created_at"}


def test_a_seller_without_subscription_also_reads_announcements(seller_client, seller):
    Announcement.objects.create(title="Bienvenue", body="Abonnez-vous pour vendre.")

    assert len(seller_client(seller).get(SELLER).json()) == 1


def test_only_the_admin_writes_announcements(seller_client, seller):
    client = seller_client(seller)

    assert client.get(ADMIN).status_code == 403
    assert client.post(ADMIN, {"title": "x", "body": "y"}, format="json").status_code == 403


def test_an_admin_or_a_visitor_cannot_use_the_seller_route(admin):
    assert APIClient().get(SELLER).status_code in (401, 403)
    assert admin.get(SELLER).status_code == 403
