"""Graphique de l'accueil vendeur : commissions par jour, semaine, mois, année."""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.commissions.models import Commission

URL = "/api/v1/seller/commissions/timeline"
NOW = datetime(2026, 11, 19, 15, 0, tzinfo=UTC)  # jeudi


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(timezone, "now", lambda: NOW)


@pytest.fixture
def earned(make_order, seller):
    def _earned(amount, when, owner=None):
        kwargs = {"seller": owner} if owner else {}
        order = make_order(**kwargs)
        commission = Commission.objects.create(
            order=order, seller=owner or seller, amount_xof=amount, due_at=when
        )
        Commission.objects.filter(pk=commission.pk).update(created_at=when)
        return commission

    return _earned


@pytest.mark.django_db
def test_month_scale_sums_commissions_per_month_and_fills_gaps(
    frozen, earned, seller, seller_client
):
    earned(5_000, NOW - timedelta(days=1))
    earned(2_500, NOW - timedelta(days=3))
    earned(4_000, datetime(2026, 9, 10, tzinfo=UTC))

    body = seller_client(seller).get(URL, {"scale": "month"}).json()

    assert body["scale"] == "month"
    assert len(body["points"]) == 12
    assert body["points"][0]["start"] == "2025-12-01"
    assert body["points"][-1] == {"start": "2026-11-01", "amount_xof": 7_500, "orders": 2}
    assert body["points"][-3] == {"start": "2026-09-01", "amount_xof": 4_000, "orders": 1}
    assert body["points"][-2] == {"start": "2026-10-01", "amount_xof": 0, "orders": 0}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("scale", "count", "first", "last"),
    [
        ("day", 30, "2026-10-21", "2026-11-19"),
        ("week", 12, "2026-08-31", "2026-11-16"),
        ("year", 5, "2022-01-01", "2026-01-01"),
    ],
)
def test_each_scale_returns_its_periods(frozen, seller, seller_client, scale, count, first, last):
    points = seller_client(seller).get(URL, {"scale": scale}).json()["points"]

    assert len(points) == count
    assert (points[0]["start"], points[-1]["start"]) == (first, last)


@pytest.mark.django_db
def test_week_groups_from_monday(frozen, earned, seller, seller_client):
    earned(1_000, datetime(2026, 11, 16, 8, tzinfo=UTC))  # lundi
    earned(2_000, datetime(2026, 11, 15, 8, tzinfo=UTC))  # dimanche précédent

    points = seller_client(seller).get(URL, {"scale": "week"}).json()["points"]

    assert points[-1] == {"start": "2026-11-16", "amount_xof": 1_000, "orders": 1}
    assert points[-2] == {"start": "2026-11-09", "amount_xof": 2_000, "orders": 1}


@pytest.mark.django_db
def test_only_the_sellers_own_commissions(frozen, earned, make_seller, seller, seller_client):
    other = make_seller(phone="+221770000555")
    earned(9_000, NOW, owner=other)

    points = seller_client(seller).get(URL, {"scale": "day"}).json()["points"]

    assert sum(p["amount_xof"] for p in points) == 0


@pytest.mark.django_db
def test_unknown_scale_is_refused(seller, seller_client):
    response = seller_client(seller).get(URL, {"scale": "hour"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_scale"


@pytest.mark.django_db
def test_admin_and_anonymous_cannot_read_it(client, admin_client):
    assert client.get(URL).status_code in (401, 403)
    assert admin_client.get(URL).status_code == 403
