"""Catégories du catalogue (DEC-114) : rayons de l'accueil vendeur et gestion par l'admin."""

import pytest
from rest_framework.test import APIClient

from apps.catalog.models import Category, Product

SECTIONS = "/api/v1/seller/catalog/sections"
PRODUCTS = "/api/v1/seller/products"
ADMIN = "/api/v1/admin/categories"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def _product(name, commission=3_000, stock=5, category=None):
    return Product.objects.create(
        name=name,
        description="d",
        price_xof=commission * 4,
        commission_xof=commission,
        stock_available=stock,
        status=Product.Status.PUBLISHED,
        category=category,
    )


@pytest.mark.django_db
def test_starter_categories_are_seeded_in_order():
    names = list(Category.objects.values_list("name", flat=True))
    assert names[:3] == ["Téléphones & Accessoires", "High-Tech & Audio", "Mode & Accessoires"]
    assert len(names) == 8


@pytest.mark.django_db
def test_sections_follow_admin_order_with_others_last(make_ordering_seller, seller_client):
    audio = Category.objects.get(name="High-Tech & Audio")
    beauty = Category.objects.get(name="Santé & Beauté")
    _product("Enceinte", category=audio)
    _product("Écouteurs", category=audio, stock=0)
    _product("Pack beauté", category=beauty)
    _product("Lampe")  # sans catégorie

    seller = make_ordering_seller(level=1)
    body = seller_client(seller).get(SECTIONS).json()

    assert [s["category"]["name"] if s["category"] else None for s in body] == [
        "High-Tech & Audio",
        "Santé & Beauté",
        None,
    ]
    audio_section = body[0]
    assert audio_section["count"] == 2
    # Disponibles d'abord, puis ordre alphabétique.
    assert [p["name"] for p in audio_section["products"]] == ["Enceinte", "Écouteurs"]
    assert audio_section["products"][0]["category"] == {
        "id": str(audio.public_id),
        "name": audio.name,
    }


@pytest.mark.django_db
def test_sections_respect_the_subscription_level(make_ordering_seller, seller_client):
    audio = Category.objects.get(name="High-Tech & Audio")
    _product("Écouteurs", commission=3_000, category=audio)
    _product("Drone", commission=20_000, category=audio)  # niveau 4 seulement

    seller = make_ordering_seller(level=1)
    body = seller_client(seller).get(SECTIONS).json()

    names = [p["name"] for s in body for p in s["products"]]
    assert names == ["Écouteurs"]
    assert body[0]["count"] == 1


@pytest.mark.django_db
def test_empty_categories_are_omitted(make_ordering_seller, seller_client):
    seller = make_ordering_seller(level=1)
    assert seller_client(seller).get(SECTIONS).json() == []


@pytest.mark.django_db
def test_product_list_filters_by_category(make_ordering_seller, seller_client):
    audio = Category.objects.get(name="High-Tech & Audio")
    _product("Enceinte", category=audio)
    _product("Lampe")
    client = seller_client(make_ordering_seller(level=1))

    in_audio = client.get(PRODUCTS, {"category": str(audio.public_id)}).json()["results"]
    others = client.get(PRODUCTS, {"category": "none"}).json()["results"]
    garbage = client.get(PRODUCTS, {"category": "pas-un-id"})

    assert [p["name"] for p in in_audio] == ["Enceinte"]
    assert [p["name"] for p in others] == ["Lampe"]
    assert garbage.status_code == 200 and garbage.json()["results"] == []


@pytest.mark.django_db
def test_admin_creates_renames_and_deletes_a_category(admin):
    created = admin.post(ADMIN, {"name": "  Objets   connectés ", "position": 5}, format="json")
    assert created.status_code == 201
    category = created.json()
    assert category["name"] == "Objets connectés"  # espaces nettoyés

    renamed = admin.patch(f"{ADMIN}/{category['id']}", {"name": "Gadgets"}, format="json")
    assert renamed.status_code == 200 and renamed.json()["name"] == "Gadgets"

    listed = admin.get(ADMIN).json()
    assert listed[0]["name"] == "Gadgets"  # position 5, avant les catégories de départ

    assert admin.delete(f"{ADMIN}/{category['id']}").status_code == 204
    assert not Category.objects.filter(name="Gadgets").exists()


@pytest.mark.django_db
def test_duplicate_name_is_refused_in_french(admin):
    response = admin.post(ADMIN, {"name": "Santé & Beauté"}, format="json")
    assert response.status_code == 400
    assert "existe déjà" in str(response.json())


@pytest.mark.django_db
def test_deleting_a_category_keeps_its_products(admin):
    audio = Category.objects.get(name="High-Tech & Audio")
    speaker = _product("Enceinte", category=audio)

    admin.delete(f"{ADMIN}/{audio.public_id}")

    speaker.refresh_from_db()
    assert speaker.category is None
    assert Product.objects.filter(pk=speaker.pk).exists()


@pytest.mark.django_db
def test_admin_sets_the_category_of_a_product(admin):
    audio = Category.objects.get(name="High-Tech & Audio")
    speaker = _product("Enceinte")
    speaker.purchase_price_xof = 6_000
    speaker.save()

    url = f"/api/v1/admin/products/{speaker.public_id}"
    response = admin.patch(url, {"category": str(audio.public_id)}, format="json")
    assert response.status_code == 200 and response.json()["category"] == str(audio.public_id)

    cleared = admin.patch(url, {"category": None}, format="json")
    assert cleared.json()["category"] is None


@pytest.mark.django_db
def test_sellers_and_visitors_cannot_manage_categories(make_seller, seller_client, client):
    seller = seller_client(make_seller())
    assert seller.get(ADMIN).status_code == 403
    assert seller.post(ADMIN, {"name": "X"}, format="json").status_code == 403
    assert client.get(ADMIN).status_code in (401, 403)
    assert client.get(SECTIONS).status_code in (401, 403)


def test_the_admin_filters_products_by_category(admin):
    tech = Category.objects.create(name="Tests filtre")
    _product("Montre", category=tech)
    _product("Lampe")

    in_tech = admin.get(f"/api/v1/admin/products?category={tech.public_id}").json()["results"]
    others = admin.get("/api/v1/admin/products?category=none").json()["results"]
    wrong = admin.get("/api/v1/admin/products?category=pas-un-id").json()["results"]

    assert [p["name"] for p in in_tech] == ["Montre"]
    assert "Lampe" in [p["name"] for p in others] and "Montre" not in [p["name"] for p in others]
    assert wrong == []
