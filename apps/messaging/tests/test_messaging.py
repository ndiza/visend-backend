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
