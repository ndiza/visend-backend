"""Suite obligatoire « Visibilité par niveau » (testing-strategy §4, DEC-21, DEC-23).

Table de vérité BR-CAT-04 (business-rules/catalog-pricing-stock.md §2), appliquée à la liste,
au détail, à la recherche et au téléchargement des médias. La création de commande est
couverte à l'étape A3.
"""

import pytest
from django.core.files.base import ContentFile

from apps.catalog.models import Product, ProductMedia

LEVEL_PRICES = {1: 9_900, 2: 14_900, 3: 19_900, 4: 24_900}
BOUNDARY_COMMISSIONS = [9_900, 9_901, 14_900, 14_901, 19_900, 19_901, 24_900, 24_901]

# DEC-121 : au niveau 4 (le plus haut), toutes les commissions sont visibles.
TRUTH_TABLE = [
    (commission, level, level == 4 or commission <= LEVEL_PRICES[level])
    for commission in BOUNDARY_COMMISSIONS
    for level in LEVEL_PRICES
]


def _product(commission, name=None, **overrides):
    values = {
        "name": name or f"Produit {commission}",
        "description": "Description",
        "price_xof": 50_000,
        "commission_xof": commission,
        "stock_available": 5,
        "status": Product.Status.PUBLISHED,
    }
    values.update(overrides)
    return Product.objects.create(**values)


@pytest.fixture
def boundary_products(db):
    return {commission: _product(commission) for commission in BOUNDARY_COMMISSIONS}


@pytest.fixture
def client_at_level(seller, subscribe, seller_client):
    def _client(level):
        subscribe(seller, level)
        return seller_client(seller)

    return _client


def _listed_ids(response):
    return {item["id"] for item in response.json()["results"]}


@pytest.mark.parametrize(("commission", "level", "visible"), TRUTH_TABLE)
def test_br_cat_04_list(boundary_products, client_at_level, commission, level, visible):
    response = client_at_level(level).get("/api/v1/seller/products?page_size=100")

    assert response.status_code == 200
    assert (str(boundary_products[commission].public_id) in _listed_ids(response)) is visible


@pytest.mark.parametrize(("commission", "level", "visible"), TRUTH_TABLE)
def test_br_cat_04_detail(boundary_products, client_at_level, commission, level, visible):
    product = boundary_products[commission]
    response = client_at_level(level).get(f"/api/v1/seller/products/{product.public_id}")

    # Abus n° 1 : hors niveau → « introuvable », jamais « interdit » (CLAUDE.md backend).
    assert response.status_code == (200 if visible else 404)


@pytest.mark.parametrize(("commission", "level", "visible"), TRUTH_TABLE)
def test_br_cat_04_search(boundary_products, client_at_level, commission, level, visible):
    response = client_at_level(level).get(f"/api/v1/seller/products?search={commission}")

    assert (str(boundary_products[commission].public_id) in _listed_ids(response)) is visible


@pytest.mark.parametrize(("commission", "level", "visible"), TRUTH_TABLE)
def test_br_cat_04_media(
    boundary_products, client_at_level, settings, tmp_path, commission, level, visible
):
    settings.MEDIA_ROOT = tmp_path
    product = boundary_products[commission]
    media = ProductMedia(product=product, kind="image")
    media.file.save("photo.jpg", ContentFile(b"image"), save=True)

    response = client_at_level(level).get(
        f"/api/v1/seller/products/{product.public_id}/media/{media.public_id}/download"
    )

    assert response.status_code == (200 if visible else 404)


def test_br_cat_04_without_paid_subscription_nothing_is_visible(
    boundary_products, seller, make_order, seller_client
):
    make_order()  # essai gratuit déjà utilisé (DEC-119)
    client = seller_client(seller)

    assert client.get("/api/v1/seller/products").json()["count"] == 0
    product = boundary_products[9_900]
    assert client.get(f"/api/v1/seller/products/{product.public_id}").status_code == 404


def test_dec119_the_trial_shows_the_level_1_catalogue(boundary_products, seller, seller_client):
    response = seller_client(seller).get("/api/v1/seller/products?page_size=100")

    assert _listed_ids(response) == {str(boundary_products[9_900].public_id)}


def test_a_pending_unpaid_upgrade_does_not_widen_visibility(
    boundary_products, seller, subscribe, seller_client
):
    """Un niveau 4 commandé mais pas payé ne débloque rien : seul le niveau payé compte."""
    subscribe(seller, 1)
    subscribe(seller, 4, status="pending")

    response = seller_client(seller).get("/api/v1/seller/products?page_size=100")

    assert str(boundary_products[9_901].public_id) not in _listed_ids(response)


def test_abuse_4_pagination_totals_exclude_out_of_level_products(
    boundary_products, client_at_level
):
    """Abus n° 4 : les totaux de pagination ne révèlent pas les produits hors niveau."""
    response = client_at_level(1).get("/api/v1/seller/products?page_size=1")

    assert response.json()["count"] == 1  # seul le produit à 9 900 XOF


def test_abuse_5_raising_the_commission_hides_the_product(product, client_at_level):
    """Abus n° 5 : l'admin passe la commission au-dessus du niveau → le produit disparaît."""
    client = client_at_level(1)
    url = f"/api/v1/seller/products/{product.public_id}"
    assert client.get(url).status_code == 200

    product.commission_xof = 9_901
    product.save()

    assert client.get(url).status_code == 404


@pytest.mark.parametrize("status", [Product.Status.DRAFT, Product.Status.ARCHIVED])
def test_unpublished_products_are_never_visible(client_at_level, status):
    product = _product(1_000, status=status)

    response = client_at_level(4).get(f"/api/v1/seller/products/{product.public_id}")

    assert response.status_code == 404


def test_dec77_out_of_stock_product_is_listed_as_unavailable(client_at_level):
    product = _product(1_000, stock_available=0)

    item = client_at_level(1).get("/api/v1/seller/products").json()["results"][0]

    assert item["id"] == str(product.public_id)
    assert item["is_available"] is False
    assert item["stock_available"] == 0


def test_available_filter_hides_out_of_stock_products(client_at_level):
    _product(1_000, name="En stock")
    _product(1_000, name="Rupture", stock_available=0)

    response = client_at_level(1).get("/api/v1/seller/products?available=true")

    assert [item["name"] for item in response.json()["results"]] == ["En stock"]


def test_dec20_seller_sees_price_commission_exact_stock_and_media_link(client_at_level):
    product = _product(3_000, stock_available=12)

    item = client_at_level(1).get(f"/api/v1/seller/products/{product.public_id}").json()

    assert item["price_xof"] == 50_000
    assert item["commission_xof"] == 3_000
    assert item["stock_available"] == 12
    assert item["is_available"] is True
    assert "id" in item and "public_id" not in item


def test_media_link_uses_public_ids_only(client_at_level, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    product = _product(1_000)
    media = ProductMedia(product=product, kind="image")
    media.file.save("photo.jpg", ContentFile(b"image"), save=True)

    item = client_at_level(1).get(f"/api/v1/seller/products/{product.public_id}").json()

    assert item["media"][0]["download_url"] == (
        f"/api/v1/seller/products/{product.public_id}/media/{media.public_id}/download"
    )


def test_media_is_handed_to_nginx_in_production(client_at_level, settings, tmp_path):
    """ADR-0009 : Nginx sert le fichier après autorisation (X-Accel-Redirect)."""
    settings.MEDIA_ROOT = tmp_path
    settings.DEBUG = False
    product = _product(1_000)
    media = ProductMedia(product=product, kind="video")
    media.file.save("demo.mp4", ContentFile(b"video"), save=True)

    response = client_at_level(1).get(
        f"/api/v1/seller/products/{product.public_id}/media/{media.public_id}/download"
    )

    assert response["X-Accel-Redirect"] == f"/protected-media/{media.file.name}"
    assert "attachment" in response["Content-Disposition"]
    assert response.content == b""


def test_a_media_cannot_be_fetched_through_another_product(client_at_level, settings, tmp_path):
    """Un identifiant de média valide, mais associé à un autre produit → 404."""
    settings.MEDIA_ROOT = tmp_path
    visible = _product(1_000)
    hidden = _product(20_000)
    media = ProductMedia(product=hidden, kind="image")
    media.file.save("photo.jpg", ContentFile(b"image"), save=True)

    response = client_at_level(1).get(
        f"/api/v1/seller/products/{visible.public_id}/media/{media.public_id}/download"
    )

    assert response.status_code == 404


def test_a_malformed_product_id_is_simply_not_found(client_at_level):
    assert client_at_level(1).get("/api/v1/seller/products/pas-un-uuid").status_code == 404


def test_products_are_listed_in_french_alphabetical_order(client_at_level):
    for name in ("Sac", "lampe", "Écouteurs", "Enceinte"):
        _product(1_000, name=name)

    response = client_at_level(1).get("/api/v1/seller/products")

    assert [item["name"] for item in response.json()["results"]] == [
        "Écouteurs",
        "Enceinte",
        "lampe",
        "Sac",
    ]


def test_media_size_is_given_before_download(client_at_level, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    product = _product(1_000)
    video = ProductMedia(product=product, kind="video")
    video.file.save("demo.mp4", ContentFile(b"x" * 2048), save=True)
    missing = ProductMedia.objects.create(product=product, kind="image", file="absent.jpg")

    media = client_at_level(1).get(f"/api/v1/seller/products/{product.public_id}").json()["media"]

    sizes = {m["id"]: m["size_bytes"] for m in media}
    assert sizes[str(video.public_id)] == 2048
    assert sizes[str(missing.public_id)] is None
