"""Vue admin des produits par catégorie : publiés, stock et niveau de chaque produit."""

import pytest
from rest_framework.test import APIClient

from apps.catalog.models import CatalogSettings, Category, Product

URL = "/api/v1/admin/catalog/overview"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def _product(name, category, commission, stock, status="published"):
    return Product.objects.create(
        name=name,
        description="d",
        price_xof=50_000,
        commission_xof=commission,
        stock_available=stock,
        status=status,
        category=category,
    )


def test_counts_published_products_and_shows_stock_and_level_per_product(admin, db):
    Category.objects.all().delete()
    tech = Category.objects.create(name="High-Tech", position=1)
    CatalogSettings.objects.update_or_create(pk=1, defaults={"low_stock_threshold": 5})
    _product("Montre", tech, 5_000, 12)
    _product("Drone", tech, 16_000, 3)
    _product("Brouillon", tech, 5_000, 0, status="draft")
    _product("Ancien", tech, 5_000, 9, status="archived")
    _product("Lampe", None, 12_000, 40)

    rows = admin.get(URL).json()

    tech_row = next(r for r in rows if r["category"] and r["category"]["name"] == "High-Tech")
    assert (tech_row["published_count"], tech_row["total_count"]) == (2, 3)
    assert tech_row["stock_total"] == 15
    products = {p["name"]: p for p in tech_row["products"]}
    assert set(products) == {"Montre", "Drone", "Brouillon"}  # archivé masqué
    assert (products["Montre"]["stock_available"], products["Montre"]["visible_from_level"]) == (
        12,
        1,
    )
    assert (products["Drone"]["low_stock"], products["Drone"]["visible_from_level"]) == (True, 3)
    others = next(r for r in rows if r["category"] is None)
    assert others["products"][0]["visible_from_level"] == 2  # 12 000 F : niveau 2


def test_only_the_admin_sees_the_overview(seller_client, seller):
    assert seller_client(seller).get(URL).status_code == 403
