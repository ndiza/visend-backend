"""Page publique (SC-01, DEC-81) : sans connexion, sans stock ni prix de vente."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.catalog.models import Product, ProductMedia

URL = "/api/v1/public/home"


def _product(name, commission, *, preview=True, status="published"):
    return Product.objects.create(
        name=name,
        description="d",
        price_xof=50_000,
        commission_xof=commission,
        purchase_price_xof=20_000,
        stock_available=7,
        status=status,
        in_public_preview=preview,
    )


@pytest.fixture
def anonymous():
    return APIClient()


def test_shows_plans_and_only_ticked_published_products_with_their_level(anonymous, db):
    _product("Montre", 7_500)
    _product("Drone", 15_000)
    _product("Caché", 5_000, preview=False)
    _product("Brouillon", 5_000, status="draft")
    _product("Sac", 12_000)
    _product("Grosse commission", 99_000)  # DEC-136 : niveau 3, sans limite

    body = anonymous.get(URL).json()

    assert [p["level"] for p in body["plans"]] == [1, 2, 3, 4]
    # DEC-136 : seuils affichés au public (« commission minimale de … par vente »).
    assert [p["min_commission_xof"] for p in body["plans"]] == [5_000, 10_000, 15_000, None]
    assert sorted(
        (p["name"], p["commission_xof"], p["required_level"]) for p in body["products"]
    ) == [
        ("Drone", 15_000, 3),
        ("Grosse commission", 99_000, 3),
        ("Montre", 7_500, 1),
        ("Sac", 12_000, 2),
    ]


def test_never_reveals_stock_prices_or_downloads(anonymous, db):
    _product("Montre", 7_500)

    raw = anonymous.get(URL).content.decode()

    for secret in ("stock", 'price_xof": 50000', "purchase", "download", "description"):
        assert secret not in raw


def test_at_most_6_products(anonymous, db):
    for i in range(8):
        _product(f"Produit {i}", 1_000 + i)

    assert len(anonymous.get(URL).json()["products"]) == 6


def test_preview_image_is_public_only_for_ticked_products(anonymous, db, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    shown, hidden = _product("Montre", 7_500), _product("Caché", 5_000, preview=False)
    for product in (shown, hidden):
        ProductMedia.objects.create(
            product=product,
            kind="image",
            file=SimpleUploadedFile("photo.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
        )

    url = anonymous.get(URL).json()["products"][0]["image_url"]
    ok = anonymous.get(url)
    refused = anonymous.get(f"/api/v1/public/products/{hidden.public_id}/image")

    assert ok.status_code == 200 and ok["Content-Disposition"] == "inline"
    assert refused.status_code == 404
