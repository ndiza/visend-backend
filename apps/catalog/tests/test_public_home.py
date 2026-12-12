"""Page publique (SC-01, DEC-81, DEC-164) : sans connexion, sans stock, prix ni produit.

DEC-164 : la page publique n'affiche plus aucun produit. `products` est entièrement retiré
de la réponse (pas une liste vide), et l'ancienne route d'image publique répond 404 pour
tout identifiant, y compris un produit anciennement coché `in_public_preview=True`.
"""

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


# --- L1-B-01 -------------------------------------------------------------------------------


def test_L1_B_01_public_home_no_longer_has_a_products_field(anonymous, db):
    _product("Montre", 7_500, preview=True)
    _product("Drone", 15_000, preview=False)

    body = anonymous.get(URL).json()

    assert "products" not in body
    assert [p["level"] for p in body["plans"]] == [1, 2, 3, 4]
    assert [p["min_commission_xof"] for p in body["plans"]] == [5_000, 10_000, 15_000, None]


def test_never_reveals_any_product_data(anonymous, db):
    _product("Montre", 7_500)

    body = anonymous.get(URL).json()
    raw = anonymous.get(URL).content.decode()

    # DEC-164 : aucune donnée produit, mais le prix des PLANS d'abonnement reste légitime
    # (architecture §3.2 : {"plans": [{level, price_xof, min_commission_xof}]}) : on vérifie
    # l'absence de la clé `products` et des données du produit (nom, commission), pas la
    # simple présence du mot « price_xof » qui appartient aussi aux plans.
    assert "products" not in body
    for secret in ("Montre", "7500", "stock", "purchase", "download", "description"):
        assert secret not in raw


# --- L1-B-02/03 : l'ancienne route d'image publique est entièrement retirée ------------------


def test_L1_B_02_the_legacy_public_image_route_is_404_even_for_a_ticked_product(
    anonymous, db, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    product = _product("Montre", 7_500, preview=True)
    ProductMedia.objects.create(
        product=product,
        kind="image",
        file=SimpleUploadedFile("photo.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"),
    )

    response = anonymous.get(f"/api/v1/public/products/{product.public_id}/image")

    assert response.status_code == 404


def test_L1_B_03_the_public_image_route_is_404_for_a_random_id(anonymous, db):
    import uuid

    response = anonymous.get(f"/api/v1/public/products/{uuid.uuid4()}/image")

    assert response.status_code == 404
