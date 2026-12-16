"""Plan de test lot L4 (DEC-162) : limites de fichiers par message et par jour.

Conception §3.5 : `send_message(..., files: list)`, `daily_usage(seller, now)`. Aucun des deux
n'existe encore (toujours `file=` unique, pas de quota journalier) : ce fichier échoue à la
collecte ou à l'exécution tant que le lot L4 n'est pas codé, ce qui est la bonne raison.

Les réglages sont toujours lus (`settings.MESSAGE_*`), jamais une valeur écrite en dur (Q-1) :
quand ils changeront, ces tests resteront valides.
"""

from datetime import UTC, datetime, time, timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.messaging.models import Message

SELLER = "/api/v1/seller/messages"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _png(name="colis.png"):
    return SimpleUploadedFile(name, PNG, content_type="image/png")


@pytest.fixture(autouse=True)
def private_media(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path


@pytest.fixture
def subscribed(seller, admin_user, subscribe):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    subscribe(seller, 1)
    return seller


# --- L4-B-11, L4-B-12 : limite par message --------------------------------------------------


@pytest.mark.django_db
def test_L4_B_11_sending_the_maximum_number_of_files_per_message_is_accepted(
    subscribed, seller_client, settings
):
    client = seller_client(subscribed)
    limit = settings.MESSAGE_MAX_FILES_PER_MESSAGE
    files = [_png(f"photo-{i}.png") for i in range(limit)]

    response = client.post(SELLER, {"files": files}, format="multipart")

    assert response.status_code == 201
    message = Message.objects.get()
    assert message.attachments.count() == limit


@pytest.mark.django_db
def test_L4_B_12_one_file_too_many_refuses_the_whole_message(subscribed, seller_client, settings):
    client = seller_client(subscribed)
    files = [_png(f"photo-{i}.png") for i in range(settings.MESSAGE_MAX_FILES_PER_MESSAGE + 1)]

    response = client.post(SELLER, {"files": files}, format="multipart")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "too_many_files"
    assert not Message.objects.exists()


# --- L4-B-13, L4-B-14 : quotas journaliers ---------------------------------------------------


@pytest.mark.django_db
def test_L4_B_13_daily_file_limit_refuses_the_31st_file_but_text_still_works(
    subscribed, seller_client, settings
):
    from apps.messaging.selectors import daily_usage

    client = seller_client(subscribed)
    daily_limit = settings.MESSAGE_MAX_FILES_PER_DAY
    sent = 0
    while sent < daily_limit:
        batch = min(settings.MESSAGE_MAX_FILES_PER_MESSAGE, daily_limit - sent)
        files = [_png(f"photo-{sent}-{i}.png") for i in range(batch)]
        ok = client.post(SELLER, {"files": files}, format="multipart")
        assert ok.status_code == 201
        sent += batch
    count, _ = daily_usage(subscribed, timezone.now())
    assert count == daily_limit

    refused = client.post(SELLER, {"files": [_png("trop.png")]}, format="multipart")
    assert refused.status_code == 400
    body = refused.json()["error"]
    assert body["code"] == "daily_file_limit"
    assert body["details"]["limit"] == daily_limit
    assert "resets_at" in body["details"]

    text_only = client.post(SELLER, {"text": "Toujours possible"}, format="json")
    assert text_only.status_code == 201


@pytest.mark.django_db
def test_L4_B_14_daily_volume_limit_is_enforced(subscribed, settings):
    from apps.messaging.models import Conversation, MessageAttachment
    from apps.messaging.services import MessageError, send_message

    conversation = Conversation.objects.create(seller=subscribed)
    message = conversation.messages.create(
        sender=Message.Sender.SELLER, author=subscribed.user, text="déjà envoyé"
    )
    already_sent = settings.MESSAGE_MAX_BYTES_PER_DAY - 1_000
    MessageAttachment.objects.create(message=message, kind="image", size_bytes=already_sent)

    oversized = SimpleUploadedFile("photo.png", PNG + b"0" * 5_000, content_type="image/png")
    with pytest.raises(MessageError) as error:
        send_message(subscribed, author=subscribed.user, sender="seller", files=[oversized])

    assert error.value.code == "daily_volume_limit"


# --- L4-B-15 : minuit UTC remet le compteur à zéro ------------------------------------------


@pytest.mark.django_db
def test_L4_B_15_counter_resets_at_midnight_utc(subscribed, seller_client, settings, monkeypatch):
    client = seller_client(subscribed)
    daily_limit = settings.MESSAGE_MAX_FILES_PER_DAY
    # Date du jour réel : l'abonnement de la fixture commence aujourd'hui (une date figée
    # dans le passé le placerait avant le début de l'abonnement).
    end_of_day = datetime.combine(datetime.now(UTC).date(), time(23, 59, 59), tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: end_of_day)

    sent = 0
    while sent < daily_limit:
        batch = min(settings.MESSAGE_MAX_FILES_PER_MESSAGE, daily_limit - sent)
        files = [_png(f"photo-{sent}-{i}.png") for i in range(batch)]
        assert client.post(SELLER, {"files": files}, format="multipart").status_code == 201
        sent += batch

    next_day = end_of_day + timedelta(seconds=2)
    monkeypatch.setattr(timezone, "now", lambda: next_day)
    from apps.messaging.selectors import daily_usage

    count, size = daily_usage(subscribed, next_day)
    assert (count, size) == (0, 0)

    retry = client.post(SELLER, {"files": [_png("nouveau.png")]}, format="multipart")
    assert retry.status_code == 201


# --- L4-B-16 : seuls les fichiers acceptés comptent -----------------------------------------


@pytest.mark.django_db
def test_L4_B_16_daily_usage_does_not_count_refused_files(subscribed, seller_client):
    from apps.messaging.selectors import daily_usage

    client = seller_client(subscribed)
    bad = client.post(
        SELLER,
        {"files": [SimpleUploadedFile("x.png", b"<script>", content_type="image/png")]},
        format="multipart",
    )
    assert bad.status_code == 400

    client.post(SELLER, {"files": [_png("ok.png")]}, format="multipart")

    count, _ = daily_usage(subscribed, timezone.now())
    assert count == 1


# --- L4-B-28 : deux envois simultanés ne dépassent jamais le quota --------------------------


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_L4_B_28_concurrent_sends_never_exceed_the_daily_quota(subscribed, settings):
    """Préremplissage à `limite - MESSAGE_MAX_FILES_PER_MESSAGE` fichiers, puis deux envois
    simultanés d'un message complet (`MESSAGE_MAX_FILES_PER_MESSAGE` fichiers) chacun : un seul
    tient dans la marge restante. Le verrou sur `Conversation` (`select_for_update`) doit
    sérialiser les deux requêtes : exactement un succès et un refus `daily_file_limit`, jamais
    les deux acceptés, jamais les deux refusés."""
    from concurrent.futures import ThreadPoolExecutor

    from apps.messaging.models import Conversation, MessageAttachment
    from apps.messaging.selectors import daily_usage
    from apps.messaging.services import MessageError, send_message

    daily_limit = settings.MESSAGE_MAX_FILES_PER_DAY
    per_message = settings.MESSAGE_MAX_FILES_PER_MESSAGE
    assert per_message <= daily_limit  # hypothèse du test : un seul envoi tient dans la marge
    preload = daily_limit - per_message

    conversation = Conversation.objects.create(seller=subscribed)
    message = conversation.messages.create(
        sender=Message.Sender.SELLER, author=subscribed.user, text="déjà envoyé"
    )
    MessageAttachment.objects.bulk_create(
        [
            MessageAttachment(message=message, kind="image", size_bytes=10, position=i)
            for i in range(preload)
        ]
    )
    count, _ = daily_usage(subscribed, timezone.now())
    assert count == preload

    def _attempt() -> str:
        files = [_png(f"concurrent-{i}.png") for i in range(per_message)]
        try:
            send_message(subscribed, author=subscribed.user, sender="seller", files=files)
        except MessageError as exc:
            return exc.code
        return "ok"

    # `ThreadPoolExecutor` + `future.result()` : toute exception imprévue (pas `MessageError`)
    # remonte dans le thread principal et fait échouer le test, au lieu d'être avalée.
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(_attempt) for _ in range(2)]
        outcomes = [future.result(timeout=30) for future in futures]

    assert sorted(outcomes) == ["daily_file_limit", "ok"]
    count, _ = daily_usage(subscribed, timezone.now())
    assert count == daily_limit
