"""DEC-162 (lot L4) : copie les pièces jointes historiques (`Message.attachment`, un seul
fichier) vers `MessageAttachment`, sans déplacer le fichier (même nom de stockage). Un fichier
absent du disque (perdu) donne `size_bytes=0`, sans faire échouer la migration (H-8 de la
conception). Réversible en no-op : revenir en arrière ne supprime ni ligne ni fichier.
"""

from django.db import migrations


def copy_legacy_attachments(apps, schema_editor):
    Message = apps.get_model("messaging", "Message")
    MessageAttachment = apps.get_model("messaging", "MessageAttachment")
    for message in Message.objects.exclude(attachment="").iterator():
        try:
            size = message.attachment.size
        except (OSError, ValueError):
            size = 0
        attachment = MessageAttachment.objects.create(
            message=message,
            file=message.attachment.name,  # même nom de stockage, aucun fichier déplacé
            kind=message.attachment_kind or "image",
            size_bytes=size,
        )
        # `created_at` (auto_now_add) vaudrait l'instant de la migration par défaut : on le
        # remet à la date du message d'origine, sinon un ancien fichier compterait dans le
        # quota journalier du jour où la migration tourne (L4-B-21). `.update()` contourne
        # `auto_now_add`, qui ne s'applique qu'à l'écriture via `save()`.
        MessageAttachment.objects.filter(pk=attachment.pk).update(created_at=message.created_at)


def noop(apps, schema_editor):
    """Pas de retour en arrière : les pièces jointes copiées et leurs fichiers sont conservés."""


class Migration(migrations.Migration):

    dependencies = [
        ("messaging", "0003_message_attachment"),
    ]

    operations = [
        migrations.RunPython(copy_legacy_attachments, noop),
    ]
