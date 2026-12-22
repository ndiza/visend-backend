"""Produits et stock côté admin (SC-32, SC-33) : création, modification, stock motivé, journal."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.catalog.models import Product
from apps.inventory.models import StockMovement

URL = "/api/v1/admin/products"
PRODUCT = {
    "name": "Montre connectée",
    "description": "Écran couleur.",
    "price_xof": 25_000,
    "commission_xof": 5_000,
    "purchase_price_xof": 14_000,
}


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def created(admin):
    return admin.post(URL, PRODUCT, format="json").json()


def _stock(admin, product_id, **payload):
    return admin.post(f"{URL}/{product_id}/stock", payload, format="json")


def test_a_new_product_starts_as_draft_with_zero_stock_and_is_logged(admin, created, admin_user):
    assert (created["status"], created["stock_available"]) == ("draft", 0)
    event = AuditEvent.objects.get(action="product.created")
    assert event.actor == admin_user
    assert event.after["price_xof"] == 25_000


def test_price_and_commission_changes_are_logged_with_before_and_after(admin, created):
    admin.patch(
        f"{URL}/{created['id']}", {"price_xof": 27_000, "commission_xof": 6_000}, format="json"
    )

    event = AuditEvent.objects.get(action="product.updated")
    assert event.before == {"price_xof": 25_000, "commission_xof": 5_000}
    assert event.after == {"price_xof": 27_000, "commission_xof": 6_000}
    journal = admin.get(f"{URL}/{created['id']}/journal").json()
    assert [e["label"] for e in journal] == ["Produit créé", "Produit modifié"]


def test_stock_cannot_be_edited_directly(admin, created):
    admin.patch(f"{URL}/{created['id']}", {"stock_available": 99}, format="json")

    assert Product.objects.get().stock_available == 0


def test_stock_entry_and_correction_need_a_reason_and_are_traced(admin, created, admin_user):
    pid = created["id"]
    assert _stock(admin, pid, kind="entry", delta=10, reason="").status_code == 400
    assert (
        _stock(admin, pid, kind="entry", delta=10, reason="Arrivage du 17/11").json()[
            "stock_available"
        ]
        == 10
    )
    assert (
        _stock(admin, pid, kind="correction", delta=-2, reason="Inventaire : 2 cassées").json()[
            "stock_available"
        ]
        == 8
    )

    movements = admin.get(f"{URL}/{pid}/stock-movements").json()
    assert [(m["delta"], m["reason"], m["note"], m["author"]) for m in movements] == [
        (-2, "correction", "Inventaire : 2 cassées", admin_user.username),
        (10, "entry", "Arrivage du 17/11", admin_user.username),
    ]
    events = AuditEvent.objects.filter(action="product.stock_adjusted").order_by("id")
    assert [(e.before["stock"], e.after["stock"], e.after["note"]) for e in events] == [
        (0, 10, "Arrivage du 17/11"),
        (10, 8, "Inventaire : 2 cassées"),
    ]


def test_stock_never_goes_negative(admin, created):
    _stock(admin, created["id"], kind="entry", delta=3, reason="Arrivage")

    refused = _stock(admin, created["id"], kind="correction", delta=-4, reason="Erreur")

    assert refused.json()["error"]["code"] == "stock_negative"
    assert Product.objects.get().stock_available == 3
    assert StockMovement.objects.count() == 1


def test_an_entry_cannot_remove_stock(admin, created):
    refused = _stock(admin, created["id"], kind="entry", delta=-1, reason="?")

    assert refused.json()["error"]["code"] == "entry_must_add"


def test_visible_from_level_follows_the_catalogue_rule(admin, created):
    """DEC-136 : niveau 1 sous 10 000 F, niveau 2 sous 15 000 F, niveau 3 au-delà."""
    assert created["visible_from_level"] == 1  # 5 000 < 10 000
    body = admin.patch(f"{URL}/{created['id']}", {"commission_xof": 10_000}, format="json").json()
    assert body["visible_from_level"] == 2
    body = admin.patch(f"{URL}/{created['id']}", {"commission_xof": 15_000}, format="json").json()
    assert body["visible_from_level"] == 3
    body = admin.patch(f"{URL}/{created['id']}", {"commission_xof": 99_000}, format="json").json()
    assert body["visible_from_level"] == 3


def test_dec137_the_admin_ticks_products_visible_during_the_trial(admin, created):
    assert created["visible_in_trial"] is False
    body = admin.patch(f"{URL}/{created['id']}", {"visible_in_trial": True}, format="json")
    assert body.status_code == 200 and body.json()["visible_in_trial"] is True
    assert Product.objects.get(public_id=created["id"]).visible_in_trial is True


def test_media_upload_follows_formats_and_removal_is_logged(admin, created, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    pid = created["id"]
    bad = admin.post(
        f"{URL}/{pid}/media",
        {"kind": "image", "file": SimpleUploadedFile("x.gif", b"GIF89a")},
        format="multipart",
    )
    assert bad.json()["error"]["code"] == "invalid_media"

    ok = admin.post(
        f"{URL}/{pid}/media",
        {"kind": "image", "file": SimpleUploadedFile("x.png", b"\x89PNG\r\n\x1a\n")},
        format="multipart",
    )
    media = ok.json()["media"][0]
    assert admin.get(media["url"]).status_code == 200
    admin.delete(media["url"])

    assert Product.objects.get().media.count() == 0
    assert list(
        AuditEvent.objects.filter(action__startswith="product.media")
        .values_list("action", flat=True)
        .order_by("id")
    ) == [
        "product.media_added",
        "product.media_removed",
    ]


def test_a_photo_can_become_the_main_one(admin, created, settings, tmp_path):
    """Position 0 = photo principale (carte du catalogue et page publique)."""
    settings.MEDIA_ROOT = tmp_path
    pid = created["id"]
    for name in ("a.png", "b.png", "c.png"):
        admin.post(
            f"{URL}/{pid}/media",
            {"kind": "image", "file": SimpleUploadedFile(name, b"\x89PNG\r\n\x1a\n")},
            format="multipart",
        )
    media = admin.get(f"{URL}/{pid}").json()["media"]
    third = media[2]

    body = admin.patch(third["url"], {"position": 0}, format="json").json()

    assert [m["id"] for m in body["media"]] == [third["id"], media[0]["id"], media[1]["id"]]
    assert [m["sort_order"] for m in body["media"]] == [0, 1, 2]
    assert AuditEvent.objects.filter(action="product.media_moved").count() == 1
    # Position au-delà de la fin : le média va en dernier.
    last = admin.patch(third["url"], {"position": 99}, format="json").json()["media"]
    assert last[-1]["id"] == third["id"]
    assert admin.patch(third["url"], {"position": -1}, format="json").status_code == 400


def test_a_product_is_archived_not_deleted(admin, created):
    assert admin.delete(f"{URL}/{created['id']}").status_code == 405
    assert Product.objects.count() == 1


def test_sellers_cannot_use_the_admin_catalogue(seller, seller_client, created):
    client = seller_client(seller)

    assert client.get(URL).status_code == 403
    assert (
        client.post(
            f"{URL}/{created['id']}/stock",
            {"kind": "entry", "delta": 5, "reason": "x"},
            format="json",
        ).status_code
        == 403
    )


def test_dec108_purchase_price_is_required_on_create_and_update(admin):
    without = {k: v for k, v in PRODUCT.items() if k != "purchase_price_xof"}

    refused = admin.post(URL, without, format="json")
    assert refused.status_code == 400
    assert not Product.objects.exists()

    legacy = Product.objects.create(**without, stock_available=0)  # produit d'avant la règle
    blocked = admin.patch(f"{URL}/{legacy.public_id}", {"name": "Autre"}, format="json")
    assert blocked.status_code == 400
    legacy.refresh_from_db()
    assert legacy.name == "Montre connectée"

    ok = admin.patch(
        f"{URL}/{legacy.public_id}", {"name": "Autre", "purchase_price_xof": 12_000}, format="json"
    )
    assert ok.json()["purchase_price_xof"] == 12_000
    zero = admin.patch(f"{URL}/{legacy.public_id}", {"purchase_price_xof": 0}, format="json")
    assert zero.status_code == 400


def test_p01_a_price_of_zero_is_refused_with_a_clear_400_on_create(admin):
    """P-01 : la base refuse 0 (product_price_positive) ; le serveur doit refuser avant,
    avec un message clair, plutôt que de laisser remonter une IntegrityError (500)."""
    payload = {**PRODUCT, "price_xof": 0}

    response = admin.post(URL, payload, format="json")

    assert response.status_code == 400
    assert "price_xof" in response.json()["error"]["details"]
    assert not Product.objects.exists()


def test_p01_a_commission_of_zero_is_refused_with_a_clear_400_on_create(admin):
    payload = {**PRODUCT, "commission_xof": 0}

    response = admin.post(URL, payload, format="json")

    assert response.status_code == 400
    assert "commission_xof" in response.json()["error"]["details"]
    assert not Product.objects.exists()


def test_p01_a_price_or_commission_of_zero_is_refused_on_update(admin, created):
    zero_price = admin.patch(f"{URL}/{created['id']}", {"price_xof": 0}, format="json")
    assert zero_price.status_code == 400
    assert "price_xof" in zero_price.json()["error"]["details"]

    zero_commission = admin.patch(f"{URL}/{created['id']}", {"commission_xof": 0}, format="json")
    assert zero_commission.status_code == 400
    assert "commission_xof" in zero_commission.json()["error"]["details"]

    assert Product.objects.get().price_xof == PRODUCT["price_xof"]
    assert Product.objects.get().commission_xof == PRODUCT["commission_xof"]


def test_p01_a_negative_price_or_commission_is_also_refused(admin):
    response = admin.post(URL, {**PRODUCT, "price_xof": -1}, format="json")
    assert response.status_code == 400

    response = admin.post(URL, {**PRODUCT, "commission_xof": -1}, format="json")
    assert response.status_code == 400


def test_L1_B_04_in_public_preview_sent_by_the_admin_has_no_effect(admin, created):
    """DEC-164 : `in_public_preview` est retiré du serializer admin ; un envoi est ignoré
    sans erreur bloquante et sans effet sur le produit ni sur la page publique."""
    response = admin.patch(f"{URL}/{created['id']}", {"in_public_preview": True}, format="json")

    assert response.status_code in (200, 400)
    assert Product.objects.get(public_id=created["id"]).in_public_preview is False
    home = admin.get("/api/v1/public/home").json()
    assert "products" not in home


@pytest.mark.django_db
def test_L1_B_05_in_public_preview_sent_by_staff_has_no_effect_either():
    from django.contrib.auth import get_user_model
    from rest_framework.test import APIClient

    staff = get_user_model().objects.create_user(
        username="employe1", password="Mdp-test-123", role="staff"
    )
    staff_client = APIClient()
    staff_client.force_login(staff)
    product = Product.objects.create(
        name="Sac",
        description="d",
        price_xof=20_000,
        commission_xof=4_000,
        purchase_price_xof=10_000,
        stock_available=3,
    )

    response = staff_client.patch(f"{URL}/{product.public_id}", {"in_public_preview": True})

    assert response.status_code in (200, 400, 403)
    product.refresh_from_db()
    assert product.in_public_preview is False


# --- Plan de test B1 (H1 : périmètre étendu aux médias produits) --------------------------


def test_B1_11_svg_filename_with_real_jpeg_bytes_is_renamed_to_jpg_and_accepted(
    admin, created, settings, tmp_path
):
    """Média produit : upload d'un .svg dont le contenu est en réalité un JPEG. Assertion
    stricte (aller-retour 1/3) : le fichier est accepté et renommé d'après sa signature
    réelle (.jpg), jamais gardé sous son extension d'origine ni refusé."""
    settings.MEDIA_ROOT = tmp_path
    pid = created["id"]
    payload = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"0" * 16

    response = admin.post(
        f"{URL}/{pid}/media",
        {"kind": "image", "file": SimpleUploadedFile("image.svg", payload)},
        format="multipart",
    )

    assert response.status_code == 201
    media = Product.objects.get(public_id=pid).media.get()
    assert media.file.name.endswith(".jpg")
    assert not media.file.name.endswith(".svg")


def test_B1_11_complement_jpg_filename_with_html_content_is_refused(
    admin, created, settings, tmp_path
):
    """Complément à B1-11 : un fichier nommé ".jpg" (extension autorisée) mais dont le contenu
    est en réalité du HTML/JS est refusé — la signature binaire réelle est vérifiée dans la
    vue admin (`add_media`), en plus de l'extension, pour les médias produits (H1)."""
    settings.MEDIA_ROOT = tmp_path
    pid = created["id"]
    payload = b"<html><script>alert(document.cookie)</script></html>"

    response = admin.post(
        f"{URL}/{pid}/media",
        {"kind": "image", "file": SimpleUploadedFile("trap.jpg", payload)},
        format="multipart",
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_media"


def test_B1_historical_svg_media_is_never_served_as_svg_or_html(admin, created, settings, tmp_path):
    """Un média historique (déposé avant le correctif, contournant la validation) dont le nom
    stocké porte une extension inattendue (".svg") n'est jamais servi avec un Content-Type
    interprétable par le navigateur (image/svg+xml, text/html) : repli sur
    `application/octet-stream`, en téléchargement forcé (devsecops MOYENNE, admin_views.py
    `AdminMediaView`)."""
    from django.core.files.base import ContentFile

    from apps.catalog.models import ProductMedia

    settings.MEDIA_ROOT = tmp_path
    product = Product.objects.get(public_id=created["id"])
    media = ProductMedia(product=product, kind=ProductMedia.Kind.IMAGE)
    media.file.save("legacy.svg", ContentFile(b"<svg onload=alert(1)></svg>"), save=True)

    response = admin.get(f"{URL}/{product.public_id}/media/{media.public_id}")

    assert response.status_code == 200
    assert response["Content-Type"] == "application/octet-stream"
    assert "attachment" in response["Content-Disposition"]
    assert response["X-Content-Type-Options"] == "nosniff"
