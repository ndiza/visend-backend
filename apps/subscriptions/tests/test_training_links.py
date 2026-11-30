"""DEC-141 : liens de formation par niveau, saisis par l'admin, ouverts par le vendeur abonné."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.subscriptions.models import TrainingLink

ADMIN = "/api/v1/admin/training-links"
SELLER = "/api/v1/seller/training-links"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def links(db):
    return {
        level: TrainingLink.objects.create(
            level_id=level, title=f"Formation niveau {level}", url=f"https://exemple.sn/n{level}"
        )
        for level in (1, 2, 3, 4)
    }


def test_the_admin_adds_changes_and_removes_a_link(admin):
    created = admin.post(
        ADMIN,
        {"level": 2, "title": "Closing WhatsApp", "url": "https://youtu.be/abc"},
        format="json",
    )
    assert created.status_code == 201
    link_id = created.json()["id"]

    changed = admin.patch(f"{ADMIN}/{link_id}", {"title": "Closing"}, format="json")
    assert changed.json()["title"] == "Closing"
    assert [row["level"] for row in admin.get(ADMIN).json()] == [2]

    assert admin.delete(f"{ADMIN}/{link_id}").status_code == 204
    assert not TrainingLink.objects.exists()


def test_a_link_must_be_a_web_address(admin):
    response = admin.post(
        ADMIN, {"level": 1, "title": "Guide", "url": "javascript:alert(1)"}, format="json"
    )

    assert response.status_code == 400
    assert not TrainingLink.objects.exists()


def test_only_the_admin_manages_links(seller_client, seller):
    assert seller_client(seller).get(ADMIN).status_code == 403


def test_a_subscriber_sees_the_links_of_its_level_and_below(
    approved_seller, subscribe, seller_client, links
):
    subscribe(approved_seller, 2)
    links[1].is_active = False
    links[1].save()

    rows = seller_client(approved_seller).get(SELLER).json()

    assert [(r["level"], r["title"]) for r in rows] == [(2, "Formation niveau 2")]
    assert rows[0]["url"] == "https://exemple.sn/n2"


def test_no_links_during_the_trial_or_after_the_cut(
    approved_seller, subscribe, seller_client, links
):
    client = seller_client(approved_seller)
    assert client.get(SELLER).json() == []  # essai gratuit

    now = timezone.now()
    subscribe(
        approved_seller,
        4,
        starts_at=now - timedelta(days=40),
        ends_at=now - timedelta(days=10),
        status="expired",
    )
    assert client.get(SELLER).json() == []  # abonnement coupé
