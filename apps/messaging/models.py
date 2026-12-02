"""Discussion entre chaque vendeur et l'équipe ADG, comme une conversation WhatsApp.

Un vendeur a une seule discussion ; il n'y voit que ses propres messages. L'admin voit toutes
les discussions. Les pièces jointes (photos, vidéos) sont rangées hors de MEDIA_ROOT et ne
sont servies qu'après contrôle d'accès.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.accounts.models import SellerProfile
from apps.core.models import PublicIdModel, TimeStampedModel
from apps.core.storage import PrivateMediaStorage


def _private_storage():
    return PrivateMediaStorage()


def _attachment_path(instance, filename):
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"messages/{uuid.uuid4().hex}.{extension}"


class Conversation(TimeStampedModel):
    seller = models.OneToOneField(
        SellerProfile, on_delete=models.PROTECT, related_name="conversation"
    )
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["-last_message_at"], name="conversation_recent_idx")]


class Message(PublicIdModel, TimeStampedModel):
    class Sender(models.TextChoices):
        SELLER = "seller", "Vendeur"
        ADMIN = "admin", "Équipe ADG"

    class Kind(models.TextChoices):
        NONE = "", "Aucune"
        IMAGE = "image", "Photo"
        VIDEO = "video", "Vidéo"

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.CharField(max_length=8, choices=Sender.choices)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    text = models.TextField(blank=True)
    attachment = models.FileField(storage=_private_storage, upload_to=_attachment_path, blank=True)
    attachment_kind = models.CharField(max_length=8, choices=Kind.choices, blank=True)
    order = models.ForeignKey(
        "orders.Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(sender__in=["seller", "admin"]), name="message_sender_valid"
            ),
            models.CheckConstraint(
                condition=~Q(text="") | ~Q(attachment=""), name="message_not_empty"
            ),
        ]
        indexes = [
            models.Index(fields=["conversation", "sender", "read_at"], name="message_unread_idx")
        ]


class Announcement(TimeStampedModel):
    """« Communiqués ADG » (DEC-150) : message court écrit par l'admin, lu par tous les vendeurs
    sur leur accueil. L'admin peut le retirer (masqué) ou le supprimer."""

    title = models.CharField(max_length=120)
    body = models.TextField(max_length=2000)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.title
