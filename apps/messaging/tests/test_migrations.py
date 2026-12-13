"""Plan de test lot L4 (DEC-162) : migration des pièces jointes historiques vers
`MessageAttachment` (conception §4.4, `0003_message_attachment` + `0004_copy_legacy_attachments`).

Ces migrations n'existent pas encore : `call_command("migrate", "messaging", "0004")` échoue
(`CommandError`/`django.db.migrations.exceptions`) tant que le lot L4 n'est pas codé — c'est la
bonne raison. Test en base réelle (PostgreSQL, `transaction=True`) : la migration doit être
exécutable sur des données existantes, pas seulement sur une base vide.
"""

import pytest
from django.core.management import call_command
from django.db import connection


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_L4_B_21_a_legacy_single_attachment_message_is_still_readable_after_migration(
    seller, admin_user, seller_client, settings, tmp_path
):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    from datetime import timedelta

    from django.core.files.base import ContentFile
    from django.utils import timezone

    from apps.accounts.models import SellerProfile
    from apps.messaging.models import Conversation, Message

    # Correction d'une erreur manifeste du plan de test : la base de test est déjà migrée à la
    # dernière version avant le test (pytest-django) ; `0004` y est donc déjà appliquée, et la
    # migrer « à nouveau » ensuite ne fait rien (RunPython déjà joué, aucune donnée à copier).
    # Il faut d'abord revenir avant `0004` (comme le fait déjà L4-B-22), créer la donnée
    # historique, puis avancer : c'est à ce moment-là que `copy_legacy_attachments` s'exécute
    # réellement sur cette donnée.
    call_command("migrate", "messaging", "0002_announcement", verbosity=0)

    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()

    conversation = Conversation.objects.create(seller=seller)
    message = Message(
        conversation=conversation,
        sender=Message.Sender.SELLER,
        author=seller.user,
        text="Ancien message",
        attachment_kind=Message.Kind.IMAGE,
    )
    message.attachment.save("colis.png", ContentFile(b"\x89PNG0000"), save=False)
    message.save()
    stored_name = message.attachment.name
    # `created_at` a `auto_now_add=True` : on le recule de 10 jours directement en base pour
    # vérifier que la pièce jointe copiée hérite de cette date ancienne (pas de l'instant de
    # la migration), sans quoi un vieux fichier compterait dans le quota du jour (L4-B-21).
    ten_days_ago = timezone.now() - timedelta(days=10)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE messaging_message SET created_at = %s WHERE id = %s",
            [ten_days_ago, message.pk],
        )
    message.refresh_from_db()

    call_command("migrate", "messaging", "0004_copy_legacy_attachments", verbosity=0)

    from apps.messaging.models import MessageAttachment
    from apps.messaging.selectors import daily_usage

    attachment = MessageAttachment.objects.get(message=message)
    assert attachment.file.name == stored_name
    assert attachment.size_bytes > 0
    assert attachment.created_at == message.created_at

    # Un ancien fichier (migré avec sa vraie date) ne doit pas compter dans le quota du jour.
    count, size = daily_usage(seller, timezone.now())
    assert (count, size) == (0, 0)

    response = seller_client(seller).get("/api/v1/seller/messages")
    body = response.json()
    assert body[0]["text"] == "Ancien message"
    assert len(body[0]["attachments"]) == 1


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_L4_B_21_bis_a_missing_file_gets_zero_size_without_failing_the_migration(
    seller, settings, tmp_path
):
    """Fichier absent du disque (perdu) : la migration ne doit pas échouer, `size_bytes=0`."""
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    from apps.messaging.models import Conversation, Message

    # Même correction que L4-B-21 ci-dessus : revenir avant `0004` pour que la migration
    # s'exécute réellement sur la donnée créée par ce test.
    call_command("migrate", "messaging", "0002_announcement", verbosity=0)

    conversation = Conversation.objects.create(seller=seller)
    message = Message.objects.create(
        conversation=conversation,
        sender=Message.Sender.SELLER,
        author=seller.user,
        text="Photo perdue",
        attachment_kind=Message.Kind.IMAGE,
    )
    # Nom de fichier renseigné, sans que le fichier existe réellement sur le disque.
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE messaging_message SET attachment = %s WHERE id = %s",
            ["messages/absent.png", message.pk],
        )

    call_command("migrate", "messaging", "0004_copy_legacy_attachments", verbosity=0)

    from apps.messaging.models import MessageAttachment

    attachment = MessageAttachment.objects.get(message_id=message.pk)
    assert attachment.size_bytes == 0


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_L4_B_22_the_reverse_migration_is_a_no_op_that_deletes_no_file(seller, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    from django.core.files.base import ContentFile

    from apps.messaging.models import Conversation, Message

    conversation = Conversation.objects.create(seller=seller)
    message = Message(
        conversation=conversation,
        sender=Message.Sender.SELLER,
        author=seller.user,
        attachment_kind=Message.Kind.IMAGE,
    )
    message.attachment.save("colis.png", ContentFile(b"\x89PNG0000"), save=False)
    message.save()

    call_command("migrate", "messaging", "0004_copy_legacy_attachments", verbosity=0)
    assert message.attachment.storage.exists(message.attachment.name)

    call_command("migrate", "messaging", "0002_announcement", verbosity=0)

    assert message.attachment.storage.exists(message.attachment.name)

    # Remonter de nouveau : réversible sans erreur, rien n'a été perdu (no-op).
    call_command("migrate", "messaging", "0004_copy_legacy_attachments", verbosity=0)
