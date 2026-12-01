"""Envoi et lecture des messages. Formats des pièces jointes : ceux des médias produits (DEC-40)."""

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.catalog.models import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES
from apps.messaging.models import Conversation, Message
from apps.orders.models import Order

MAX_TEXT = 4_000


class MessageError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _kind_of(uploaded) -> str | None:
    """Type réel du fichier d'après sa signature binaire (pas seulement l'extension)."""
    head = uploaded.read(12)
    uploaded.seek(0)
    if (
        head.startswith(b"\xff\xd8\xff")
        or head.startswith(b"\x89PNG\r\n\x1a\n")
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    ):
        return Message.Kind.IMAGE
    if head[4:8] == b"ftyp":  # conteneur MP4
        return Message.Kind.VIDEO
    return None


def conversation_for(seller: SellerProfile) -> Conversation:
    return Conversation.objects.get_or_create(seller=seller)[0]


def send_message(
    seller: SellerProfile,
    *,
    author,
    sender: str,
    text: str = "",
    file=None,
    order_public_id=None,
) -> Message:
    text = (text or "").strip()
    if not text and file is None:
        raise MessageError("empty_message", "Écrivez un message ou joignez une photo ou vidéo.")
    if len(text) > MAX_TEXT:
        raise MessageError("message_too_long", f"Message trop long ({MAX_TEXT} caractères max).")
    kind = ""
    if file is not None:
        kind = _kind_of(file)
        if kind is None:
            raise MessageError("invalid_attachment", "Photo JPG, PNG, WebP ou vidéo MP4 seulement.")
        limit = MAX_VIDEO_BYTES if kind == Message.Kind.VIDEO else MAX_IMAGE_BYTES
        if file.size > limit:
            raise MessageError(
                "attachment_too_large", f"Fichier trop lourd (maximum {limit // 2**20} Mo)."
            )
    order = None
    if order_public_id:
        # Un vendeur ne peut citer que ses propres commandes (isolation entre vendeurs).
        order = Order.objects.filter(public_id=order_public_id, seller=seller).first()
        if order is None:
            raise MessageError("unknown_order", "Commande introuvable.")
    with transaction.atomic():
        conversation = Conversation.objects.select_for_update().get(pk=conversation_for(seller).pk)
        message = Message.objects.create(
            conversation=conversation,
            sender=sender,
            author=author,
            text=text,
            attachment=file or "",
            attachment_kind=kind,
            order=order,
        )
        conversation.last_message_at = message.created_at
        conversation.save(update_fields=["last_message_at", "updated_at"])
    return message


def mark_read(conversation: Conversation, *, reader: str) -> int:
    """Marque lus les messages reçus par `reader` (ceux envoyés par l'autre partie)."""
    other = Message.Sender.ADMIN if reader == Message.Sender.SELLER else Message.Sender.SELLER
    return conversation.messages.filter(sender=other, read_at__isnull=True).update(
        read_at=timezone.now()
    )


def unread_for_seller(seller: SellerProfile) -> int:
    return Message.objects.filter(
        conversation__seller=seller, sender=Message.Sender.ADMIN, read_at__isnull=True
    ).count()


def unread_for_admin() -> int:
    return Message.objects.filter(sender=Message.Sender.SELLER, read_at__isnull=True).count()
