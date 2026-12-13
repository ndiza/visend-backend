"""DEC-162 (lot L4) : plusieurs pièces jointes par message.

Additive : `MessageAttachment` est un nouveau modèle, aucune colonne n'est supprimée.
La contrainte `message_not_empty` est retirée (le service garantit « texte ou au moins un
fichier », voir `apps.messaging.services.send_message`) : un message ne peut plus être
entièrement vide, mais ce n'est plus vérifié par une pièce jointe unique en base.
"""

import uuid

import django.db.models.deletion
from django.db import migrations, models

import apps.messaging.models


class Migration(migrations.Migration):

    dependencies = [
        ("messaging", "0002_announcement"),
    ]

    operations = [
        migrations.CreateModel(
            name="MessageAttachment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("public_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                (
                    "file",
                    models.FileField(
                        storage=apps.messaging.models._private_storage,
                        upload_to=apps.messaging.models._attachment_path,
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("image", "Photo"), ("video", "Vidéo")], max_length=8
                    ),
                ),
                ("size_bytes", models.PositiveBigIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("position", models.PositiveSmallIntegerField(default=0)),
                (
                    "message",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="attachments",
                        to="messaging.message",
                    ),
                ),
            ],
            options={
                "ordering": ["position", "id"],
            },
        ),
        migrations.RemoveConstraint(
            model_name="message",
            name="message_not_empty",
        ),
    ]
