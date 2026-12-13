"""Plan de test B1 : pièce jointe piégée dans la messagerie (nom d'après le contenu réel,
jamais d'après l'extension fournie ; en-têtes de sécurité à la lecture).

Hypothèses du plan : H2 (liste blanche de Content-Type servie par MessageFileView :
image/jpeg, image/png, image/webp, video/mp4, video/quicktime) ; H3 (une boîte "ftyp"
tronquée ou de sous-type non reconnu est refusée — sauf QuickTime "qt  ", accepté en .mov
pour ne pas régresser sur les vidéos iPhone, déjà acceptées avant le correctif B1).
"""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.messaging.models import Message
from apps.messaging.services import MessageError, send_message

SELLER = "/api/v1/seller/messages"

JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01"  # signature JPEG réelle
PNG_HEAD = b"\x89PNG\r\n\x1a\n"
WEBP_HEAD = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP"


def _ftyp(subtype: bytes, extra: bytes = b"0" * 20) -> bytes:
    """Boîte MP4 "ftyp" valide (taille, type, sous-type) suivie d'un peu de contenu."""
    return b"\x00\x00\x00\x18" + b"ftyp" + subtype + extra


@pytest.fixture(autouse=True)
def private_media(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path


@pytest.fixture(autouse=True)
def _seller_can_write(seller, admin_user, subscribe):
    """Correction d'une erreur manifeste du plan de test : ce fichier (plan B1, antérieur à
    DEC-162) porte sur la validation des pièces jointes, pas sur le droit d'écrire. Sans ceci,
    le `seller` par défaut (jamais approuvé ni abonné) serait bloqué par
    `messaging_subscribers_only` (lot L4) avant même d'atteindre le scénario testé."""
    from django.utils import timezone

    from apps.accounts.models import SellerProfile

    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    if not seller.subscriptions.filter(status="active").exists():
        subscribe(seller, 1)
    return seller


# --- B1-01 à B1-03 : extension piégée sur un fichier dont le contenu réel est une image ------


def test_B1_01_html_filename_with_real_jpeg_bytes_is_stored_as_jpg(seller):
    """Un fichier .html dont les octets sont ceux d'un vrai JPEG doit être renommé .jpg,
    jamais gardé en .html (sinon il serait servi comme une page HTML, exécutable)."""
    payload = JPEG_HEAD + b"<script>alert(document.cookie)</script>"
    message = send_message(
        seller,
        author=seller.user,
        sender=Message.Sender.SELLER,
        file=SimpleUploadedFile("piege.html", payload, content_type="text/html"),
    )
    assert message.attachment.name.endswith(".jpg")
    assert not message.attachment.name.endswith(".html")


def test_B1_02_js_filename_with_real_png_bytes_is_stored_as_png(seller):
    payload = PNG_HEAD + b"var x = 1;"
    message = send_message(
        seller,
        author=seller.user,
        sender=Message.Sender.SELLER,
        file=SimpleUploadedFile("script.js", payload, content_type="application/javascript"),
    )
    assert message.attachment.name.endswith(".png")


def test_B1_03_svg_filename_with_real_webp_bytes_is_stored_as_webp(seller):
    payload = WEBP_HEAD + b"<svg onload=alert(1)>"
    message = send_message(
        seller,
        author=seller.user,
        sender=Message.Sender.SELLER,
        file=SimpleUploadedFile("image.svg", payload, content_type="image/svg+xml"),
    )
    assert message.attachment.name.endswith(".webp")


# --- B1-04 à B1-06 : vidéos (boîte ftyp) -------------------------------------------------


def test_B1_04_html_filename_with_valid_isom_ftyp_is_stored_as_mp4(seller):
    payload = _ftyp(b"isom")
    message = send_message(
        seller,
        author=seller.user,
        sender=Message.Sender.SELLER,
        file=SimpleUploadedFile("video-piegee.html", payload, content_type="text/html"),
    )
    assert message.attachment.name.endswith(".mp4")


def test_B1_05_truncated_ftyp_box_is_refused(seller):
    """Boîte "ftyp" présente mais sans sous-type lisible (moins de 12 octets) : doit être
    refusée. Aujourd'hui, `_kind_of` ne regarde que les octets 4-7 ("ftyp") et accepte le
    fichier quand même : ce test échoue tant que le sous-type n'est pas vérifié (H3)."""
    payload = b"\x00\x00\x00\x18ftyp"  # 8 octets : pas de sous-type du tout
    with pytest.raises(MessageError) as exc:
        send_message(
            seller,
            author=seller.user,
            sender=Message.Sender.SELLER,
            file=SimpleUploadedFile("trop-court.mp4", payload, content_type="video/mp4"),
        )
    assert exc.value.code == "invalid_attachment"
    assert not Message.objects.exists()


def test_B1_06_unknown_ftyp_subtype_is_refused(seller):
    """Boîte "ftyp" avec un sous-type réellement hors liste (ex. "wmv " fictif) : refusée.
    Aujourd'hui, `_kind_of` accepte n'importe quel sous-type : ce test échoue tant qu'une
    liste blanche de sous-types n'existe pas (H3). QuickTime "qt  " est traité séparément
    (test_B1_06_bis) : retour d'orchestrateur, aller-retour 1/3 — les vidéos iPhone
    (QuickTime) étaient acceptées avant le correctif B1, elles le restent, sous .mov."""
    payload = _ftyp(b"wmv ")
    with pytest.raises(MessageError) as exc:
        send_message(
            seller,
            author=seller.user,
            sender=Message.Sender.SELLER,
            file=SimpleUploadedFile("windows.mp4", payload, content_type="video/mp4"),
        )
    assert exc.value.code == "invalid_attachment"
    assert not Message.objects.exists()


def test_B1_06_bis_quicktime_ftyp_is_accepted_and_stored_as_mov(seller):
    """Vidéo filmée sur iPhone (boîte "ftyp" QuickTime "qt  "), déguisée en .html : acceptée
    (comme avant le correctif B1) et renommée .mov d'après sa signature réelle, jamais gardée
    sous son extension d'origine ni confondue avec un MP4."""
    payload = _ftyp(b"qt  ")
    message = send_message(
        seller,
        author=seller.user,
        sender=Message.Sender.SELLER,
        file=SimpleUploadedFile("video-iphone.html", payload, content_type="text/html"),
    )
    assert message.attachment.name.endswith(".mov")
    assert not message.attachment.name.endswith(".html")


def test_B1_06_ter_iso5_ftyp_is_accepted_and_stored_as_mp4(seller):
    """Vidéo de téléphone avec la marque ISO base media récente "iso5" (aller-retour 1/3,
    non-régression demandée sur les vidéos de téléphone) : acceptée et stockée en .mp4."""
    payload = _ftyp(b"iso5")
    message = send_message(
        seller,
        author=seller.user,
        sender=Message.Sender.SELLER,
        file=SimpleUploadedFile("video-android.html", payload, content_type="text/html"),
    )
    assert message.attachment.name.endswith(".mp4")


# --- B1-07 : non-régression, contenu sans signature connue -------------------------------


def test_B1_07_plain_text_with_jpg_extension_is_still_refused(seller):
    """Non-régression : un fichier .jpg dont le contenu n'a aucune signature connue (ici du
    texte/script) reste refusé, comme avant le correctif (déjà couvert par `_kind_of`)."""
    with pytest.raises(MessageError) as exc:
        send_message(
            seller,
            author=seller.user,
            sender=Message.Sender.SELLER,
            file=SimpleUploadedFile(
                "x.jpg", b"<script>alert(1)</script>", content_type="image/jpeg"
            ),
        )
    assert exc.value.code == "invalid_attachment"


# --- B1-13 : non-régression, taille maximale -----------------------------------------------


def test_B1_13_oversized_image_is_still_refused(seller):
    """Non-régression : une image JPEG valide de plus de 10 Mo reste refusée (taille), quel
    que soit le nom déduit de son contenu."""
    payload = JPEG_HEAD + b"0" * (11 * 1024 * 1024)
    with pytest.raises(MessageError) as exc:
        send_message(
            seller,
            author=seller.user,
            sender=Message.Sender.SELLER,
            file=SimpleUploadedFile("photo.jpg", payload, content_type="image/jpeg"),
        )
    assert exc.value.code == "attachment_too_large"


# --- B1-08, B1-09 : réponse de MessageFileView ---------------------------------------------


def test_B1_08_file_response_content_type_comes_from_server_whitelist(seller, seller_client):
    """Le Content-Type servi est celui de la liste blanche du serveur (image/jpeg pour une
    photo), jamais déduit du nom de fichier stocké."""
    client = seller_client(seller)
    photo = client.post(
        SELLER,
        {"file": SimpleUploadedFile("colis.jpg", JPEG_HEAD + b"0" * 32, content_type="image/jpeg")},
        format="multipart",
    ).json()
    response = client.get(photo["attachment"]["url"])
    assert response.status_code == 200
    assert response["Content-Type"] == "image/jpeg"


def test_B1_08_bis_quicktime_video_is_served_as_video_quicktime(seller, seller_client):
    """Une vidéo QuickTime (iPhone) est servie en `video/quicktime`, depuis la liste blanche
    du serveur (aller-retour 1/3 : pas de régression sur les vidéos de téléphone)."""
    client = seller_client(seller)
    video = client.post(
        SELLER,
        {"file": SimpleUploadedFile("clip.mov", _ftyp(b"qt  "), content_type="video/quicktime")},
        format="multipart",
    ).json()
    response = client.get(video["attachment"]["url"])
    assert response.status_code == 200
    assert response["Content-Type"] == "video/quicktime"


def test_B1_09_file_response_has_nosniff_and_a_script_blocking_csp(seller, seller_client):
    """La réponse d'une pièce jointe impose `X-Content-Type-Options: nosniff` et une CSP qui
    empêche toute exécution de script."""
    client = seller_client(seller)
    photo = client.post(
        SELLER,
        {"file": SimpleUploadedFile("colis.jpg", JPEG_HEAD + b"0" * 32, content_type="image/jpeg")},
        format="multipart",
    ).json()
    response = client.get(photo["attachment"]["url"])
    assert response.get("X-Content-Type-Options") == "nosniff"
    csp = response.get("Content-Security-Policy", "")
    assert "script-src 'none'" in csp or "sandbox" in csp


# --- B1-10 : donnée historique mal nommée (contournant la validation) ----------------------


# --- Lot L4 (DEC-162) : isolation des pièces jointes avec `MessageAttachment` ----------------
#
# Import local de `MessageAttachment` : ce modèle n'existe pas encore (conception §4.4). Seuls
# ces deux tests échouent tant que la migration et le modèle ne sont pas créés.


def test_L4_B_19_another_sellers_attachment_is_not_found(seller, make_seller, seller_client):
    from django.core.files.base import ContentFile

    from apps.messaging.models import Conversation, Message, MessageAttachment

    other = make_seller()
    conversation = Conversation.objects.create(seller=other)
    message = Message.objects.create(
        conversation=conversation, sender=Message.Sender.SELLER, author=other.user, text="Privé"
    )
    attachment = MessageAttachment(message=message, kind="image", size_bytes=4)
    attachment.file.save("x.png", ContentFile(PNG_HEAD + b"0" * 8), save=True)

    client = seller_client(seller)
    found = client.get(f"/api/v1/messages/files/{attachment.public_id}")
    missing = client.get("/api/v1/messages/files/00000000-0000-0000-0000-000000000000")

    assert found.status_code == 404
    assert missing.status_code == 404


def test_L4_B_20_the_legacy_route_keeps_the_same_access_control(seller, make_seller, seller_client):
    from django.core.files.base import ContentFile

    other = make_seller()
    from apps.messaging.models import Conversation, Message

    conversation = Conversation.objects.create(seller=other)
    message = Message(
        conversation=conversation,
        sender=Message.Sender.SELLER,
        author=other.user,
        attachment_kind=Message.Kind.IMAGE,
    )
    message.attachment.save("x.png", ContentFile(PNG_HEAD + b"0" * 8), save=False)
    message.save()

    response = seller_client(seller).get(f"/api/v1/messages/{message.public_id}/file")

    assert response.status_code == 404


def test_B1_10_historically_mislabeled_attachment_is_never_served_as_html(seller, seller_client):
    """Un message créé directement en base (contournant la validation), avec un nom de
    fichier stocké en .html, ne doit jamais être servi comme `text/html` ni
    `application/javascript` : repli sur `application/octet-stream`, ou refus (404/415)."""
    from django.core.files.base import ContentFile

    from apps.messaging.models import Conversation

    conversation = Conversation.objects.create(seller=seller)
    message = Message(
        conversation=conversation,
        sender=Message.Sender.SELLER,
        author=seller.user,
        attachment_kind=Message.Kind.IMAGE,
    )
    message.attachment.save(
        "legacy.html", ContentFile(JPEG_HEAD + b"<script>alert(1)</script>"), save=False
    )
    message.save()

    client = seller_client(seller)
    url = f"/api/v1/messages/{message.public_id}/file"
    response = client.get(url)
    if response.status_code == 200:
        assert response["Content-Type"] not in ("text/html", "application/javascript")
    else:
        assert response.status_code in (404, 415)
