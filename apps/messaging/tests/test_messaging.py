"""Messagerie vendeur ↔ équipe ADG, comme WhatsApp : une discussion par vendeur."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.messaging.models import Message

SELLER = "/api/v1/seller/messages"
ADMIN_LIST = "/api/v1/admin/conversations"

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 32


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture(autouse=True)
def private_media(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path


@pytest.fixture(autouse=True)
def _seller_can_write(seller, admin_user, subscribe):
    """Correction d'une erreur manifeste du plan de test : les scénarios de ce fichier
    antérieurs à DEC-162 (lot L4) portent sur la messagerie elle-même (fils, pièces jointes,
    non-régressions), pas sur le droit d'écrire. Sans ceci, le `seller` par défaut (jamais
    approuvé ni abonné) serait bloqué par `messaging_subscribers_only` avant même d'atteindre
    le scénario testé."""
    from django.utils import timezone

    from apps.accounts.models import SellerProfile

    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    if not seller.subscriptions.filter(status="active").exists():
        subscribe(seller, 1)
    return seller


def _thread(seller):
    return f"{ADMIN_LIST}/{seller.public_id}/messages"


def test_seller_writes_admin_sees_the_conversation_with_unread_count(seller, seller_client, admin):
    client = seller_client(seller)
    assert client.post(SELLER, {"text": "Bonjour, mon colis ?"}, format="json").status_code == 201
    client.post(SELLER, {"text": "Merci"}, format="json")

    rows = admin.get(ADMIN_LIST).json()
    assert len(rows) == 1
    assert (rows[0]["seller_id"], rows[0]["unread"], rows[0]["last_text"]) == (
        str(seller.public_id),
        2,
        "Merci",
    )
    assert admin.get("/api/v1/admin/messages/unread").json() == {"unread": 2}

    thread = admin.get(_thread(seller)).json()  # l'admin ouvre : messages lus
    assert [m["text"] for m in thread] == ["Bonjour, mon colis ?", "Merci"]
    assert admin.get(ADMIN_LIST).json()[0]["unread"] == 0


def test_admin_replies_and_the_seller_sees_it_once_unread(seller, seller_client, admin):
    client = seller_client(seller)
    client.post(SELLER, {"text": "Question"}, format="json")
    assert admin.post(_thread(seller), {"text": "On s'en occupe"}, format="json").status_code == 201

    assert client.get(f"{SELLER}/unread").json() == {"unread": 1}
    thread = client.get(SELLER).json()
    assert [(m["sender"], m["text"]) for m in thread] == [
        ("seller", "Question"),
        ("admin", "On s'en occupe"),
    ]
    assert client.get(f"{SELLER}/unread").json() == {"unread": 0}


def test_a_seller_never_sees_another_sellers_messages(seller, make_seller, seller_client, admin):
    other = make_seller()
    seller_client(other).post(SELLER, {"text": "Message privé"}, format="json")

    assert seller_client(seller).get(SELLER).json() == []
    assert seller_client(seller).get(ADMIN_LIST).status_code == 403


def test_photo_and_video_attachments_are_served_only_to_their_seller_and_admin(
    seller, make_seller, seller_client, admin
):
    client = seller_client(seller)
    photo = client.post(
        SELLER, {"file": SimpleUploadedFile("colis.png", PNG)}, format="multipart"
    ).json()
    video = client.post(
        SELLER,
        {"text": "Voici", "file": SimpleUploadedFile("v.mp4", MP4)},
        format="multipart",
    ).json()

    assert (photo["attachment"]["kind"], video["attachment"]["kind"]) == ("image", "video")
    url = photo["attachment"]["url"]
    assert client.get(url).status_code == 200
    assert admin.get(url).status_code == 200
    assert seller_client(make_seller()).get(url).status_code == 404
    assert admin.get(ADMIN_LIST).json()[0]["last_text"] == "Voici"


def test_bad_files_and_empty_messages_are_refused(seller, seller_client):
    client = seller_client(seller)
    fake = client.post(
        SELLER, {"file": SimpleUploadedFile("x.png", b"<script>")}, format="multipart"
    )
    empty = client.post(SELLER, {"text": "   "}, format="json")

    assert fake.json()["error"]["code"] == "invalid_attachment"
    assert empty.json()["error"]["code"] == "empty_message"
    assert not Message.objects.exists()


# --- Lot L4 (DEC-162) : plusieurs fichiers, admin/employé sans limite, message texte seul ----
#
# Conception §3.5 : `send_message(..., files: list)` accepte `files[]` (0 à N). Le champ `file`
# (singulier) reste accepté pour compatibilité. Imports locaux : tant que le lot L4 n'est pas
# codé, seuls les tests qui en dépendent échouent (pas tout le fichier `test_messaging.py`).


def _approved_subscribed(seller, admin_user, subscribe):
    from django.utils import timezone

    from apps.accounts.models import SellerProfile

    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    # `seller` est déjà abonné par le fixture `_seller_can_write` (autouse) : éviter un
    # second abonnement actif, refusé par `subscription_one_active_per_seller`.
    if not seller.subscriptions.filter(status="active").exists():
        subscribe(seller, 1)
    return seller


def test_L4_B_17_admin_has_no_file_limit_per_message(seller, admin, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    limit = getattr(settings, "MESSAGE_MAX_FILES_PER_MESSAGE", 5)
    files = [SimpleUploadedFile(f"p{i}.png", PNG) for i in range(limit + 5)]

    response = admin.post(
        f"{ADMIN_LIST}/{seller.public_id}/messages", {"files": files}, format="multipart"
    )

    assert response.status_code == 201


def test_L4_B_23_empty_text_with_only_files_is_valid(
    seller, admin_user, subscribe, seller_client, tmp_path, settings
):  # noqa: E501
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    seller = _approved_subscribed(seller, admin_user, subscribe)
    client = seller_client(seller)

    response = client.post(
        SELLER, {"files": [SimpleUploadedFile("p.png", PNG)]}, format="multipart"
    )  # noqa: E501

    assert response.status_code == 201


def test_L4_B_24_empty_message_without_text_nor_file_is_refused(
    seller, admin_user, subscribe, seller_client
):  # noqa: E501
    seller = _approved_subscribed(seller, admin_user, subscribe)
    client = seller_client(seller)

    response = client.post(SELLER, {}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "empty_message"


def test_L4_B_25_the_singular_file_field_is_still_accepted(
    seller, admin_user, subscribe, seller_client, tmp_path, settings
):  # noqa: E501
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    seller = _approved_subscribed(seller, admin_user, subscribe)
    client = seller_client(seller)

    response = client.post(SELLER, {"file": SimpleUploadedFile("p.png", PNG)}, format="multipart")

    assert response.status_code == 201
    assert response.json()["attachments"][0]["kind"] == "image"


def test_a_seller_can_attach_only_its_own_order(seller, make_seller, make_order, seller_client):
    mine = make_order()
    theirs = make_order(seller=make_seller())
    client = seller_client(seller)

    ok = client.post(SELLER, {"text": "À propos", "order_id": str(mine.public_id)}, format="json")
    ko = client.post(SELLER, {"text": "Et ça", "order_id": str(theirs.public_id)}, format="json")

    assert ok.json()["order"] == {
        "id": str(mine.public_id),
        "code": mine.code,
        "customer_name": mine.customer_name,
        "created_at": mine.created_at.isoformat(),
    }
    assert ko.json()["error"]["code"] == "unknown_order"


def test_admin_conversations_preview_is_plural_for_several_attachments(
    seller, seller_client, admin, tmp_path, settings
):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    client = seller_client(seller)
    client.post(
        SELLER,
        {"files": [SimpleUploadedFile(f"p{i}.png", PNG) for i in range(3)]},
        format="multipart",
    )

    rows = admin.get(ADMIN_LIST).json()

    assert rows[0]["last_text"] == "📷 3 photos"


def test_admin_conversations_list_does_not_grow_queries_with_conversation_count(
    seller, admin_user, subscribe, make_seller, seller_client, admin, tmp_path, settings
):
    """Non-régression (relecture) : une page avec plusieurs discussions ne doit pas faire une
    requête par discussion affichée (dernier message, pièces jointes, non-lus) : le nombre de
    requêtes ne doit pas dépendre du nombre de discussions."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    settings.PRIVATE_MEDIA_ROOT = tmp_path
    seller_client(seller).post(SELLER, {"text": "Bonjour"}, format="json")
    with CaptureQueriesContext(connection) as one:
        assert admin.get(ADMIN_LIST).status_code == 200

    for s in (make_seller(), make_seller()):
        _approved_subscribed(s, admin_user, subscribe)
        seller_client(s).post(SELLER, {"text": "Bonjour"}, format="json")
    with CaptureQueriesContext(connection) as three:
        response = admin.get(ADMIN_LIST)

    assert response.status_code == 200
    assert len(response.json()) == 3
    assert len(three) == len(one)


def test_files_already_written_are_deleted_if_an_error_happens_afterwards(
    seller, admin_user, subscribe, monkeypatch, settings, tmp_path
):
    """Le stockage des fichiers n'est pas annulé par `transaction.atomic()` : si quelque
    chose échoue après l'écriture (ici, la mise à jour de la conversation), les fichiers déjà
    écrits doivent être supprimés, pas laissés orphelins sur le disque."""
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    seller = _approved_subscribed(seller, admin_user, subscribe)
    from apps.messaging.models import Conversation, MessageAttachment
    from apps.messaging.services import send_message

    original_save = Conversation.save

    def _boom(self, *args, **kwargs):
        if kwargs.get("update_fields") == ["last_message_at", "updated_at"]:
            raise RuntimeError("panne simulée après l'écriture des fichiers")
        return original_save(self, *args, **kwargs)

    monkeypatch.setattr(Conversation, "save", _boom)

    with pytest.raises(RuntimeError):
        send_message(
            seller,
            author=seller.user,
            sender="seller",
            files=[SimpleUploadedFile("a.png", PNG), SimpleUploadedFile("b.png", PNG)],
        )

    assert not MessageAttachment.objects.exists()
    stored = list((tmp_path / "messages").iterdir()) if (tmp_path / "messages").exists() else []
    assert stored == []
