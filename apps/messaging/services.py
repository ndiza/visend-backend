"""Envoi et lecture des messages. Formats des pièces jointes : ceux des médias produits (DEC-40).

DEC-162 (lot L4) : plusieurs fichiers par message, avec des limites par message et par jour
pour un vendeur (réglages `settings.MESSAGE_*`, PROPOSITION — NON VALIDÉE). Admin et employé
n'ont aucune de ces limites (H-18) : seules les règles de type et de taille par fichier leur
restent. Le droit d'écrire selon l'abonnement (`write_access`) est contrôlé par la vue API
(`apps.messaging.api.views`), pas ici : cette fonction reste appelable directement (tests,
scripts) sans dépendre de l'état d'abonnement du vendeur.
"""

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.catalog.models import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES
from apps.core.file_signatures import IMAGE, detect_kind_and_extension
from apps.messaging.models import Conversation, Message, MessageAttachment
from apps.messaging.selectors import daily_usage, day_bounds
from apps.orders.models import Order

MAX_TEXT = 4_000


class MessageError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _kind_and_extension_of(uploaded) -> tuple[str, str] | tuple[None, None]:
    """Type réel du fichier d'après sa signature binaire (jamais d'après son extension ni son
    `Content-Type` déclaré) : B1 (security-architecture §6)."""
    kind, extension = detect_kind_and_extension(uploaded)
    if kind is None:
        return None, None
    return (Message.Kind.IMAGE if kind == IMAGE else Message.Kind.VIDEO), extension


def conversation_for(seller: SellerProfile) -> Conversation:
    return Conversation.objects.get_or_create(seller=seller)[0]


def send_message(
    seller: SellerProfile,
    *,
    author,
    sender: str,
    text: str = "",
    file=None,
    files=(),
    order_public_id=None,
) -> Message:
    # Compatibilité : le champ `file` (singulier) reste accepté, ajouté à `files` (conception
    # §3.5). Les deux ne sont jamais envoyés ensemble par l'écran, mais rien ne l'interdit ici.
    all_files = [f for f in (*files, file) if f is not None]

    # (le droit d'écrire selon l'abonnement, étape (1) de la conception, est déjà vérifié par
    # la vue avant d'appeler cette fonction : voir le docstring du module).

    # (2) Message non vide : texte ou au moins un fichier.
    text = (text or "").strip()
    if not text and not all_files:
        raise MessageError("empty_message", "Écrivez un message ou joignez une photo ou vidéo.")
    if len(text) > MAX_TEXT:
        raise MessageError("message_too_long", f"Message trop long ({MAX_TEXT} caractères max).")

    # (3) Au plus `MESSAGE_MAX_FILES_PER_MESSAGE` fichiers par message, pour un vendeur
    # seulement (H-18) : refus total, rien n'est enregistré, même les premiers valides.
    if sender == Message.Sender.SELLER and len(all_files) > settings.MESSAGE_MAX_FILES_PER_MESSAGE:
        raise MessageError(
            "too_many_files",
            f"{settings.MESSAGE_MAX_FILES_PER_MESSAGE} fichiers maximum par message.",
        )

    # (4) Type réel et taille de chaque fichier (B1, inchangé, pour tout expéditeur).
    validated: list[tuple] = []
    total_bytes = 0
    for uploaded in all_files:
        kind, extension = _kind_and_extension_of(uploaded)
        if kind is None:
            raise MessageError(
                "invalid_attachment",
                "Format non pris en charge : envoyez une photo (JPG, PNG, WebP) ou une "
                "vidéo (MP4 ou MOV).",
            )
        limit = MAX_VIDEO_BYTES if kind == Message.Kind.VIDEO else MAX_IMAGE_BYTES
        if uploaded.size > limit:
            raise MessageError(
                "attachment_too_large", f"Fichier trop lourd (maximum {limit // 2**20} Mo)."
            )
        # Le fichier est nommé d'après son type réel, jamais d'après l'extension fournie par
        # l'expéditeur (B1) : `_attachment_path` en dérive le nom stocké.
        uploaded.name = f"attachment.{extension}"
        validated.append((uploaded, kind))
        total_bytes += uploaded.size

    order = None
    if order_public_id:
        # Un vendeur ne peut citer que ses propres commandes (isolation entre vendeurs).
        order = Order.objects.filter(public_id=order_public_id, seller=seller).first()
        if order is None:
            raise MessageError("unknown_order", "Commande introuvable.")

    with transaction.atomic():
        # Le verrou sur la conversation sérialise aussi les envois d'un même vendeur (5) :
        # deux envois presque simultanés ne peuvent jamais, ensemble, dépasser le quota.
        conversation = Conversation.objects.select_for_update().get(pk=conversation_for(seller).pk)
        now = timezone.now()
        if sender == Message.Sender.SELLER and validated:
            count, size = daily_usage(seller, now)
            if count + len(validated) > settings.MESSAGE_MAX_FILES_PER_DAY:
                _, resets_at = day_bounds(now)
                raise MessageError(
                    "daily_file_limit",
                    f"{settings.MESSAGE_MAX_FILES_PER_DAY} fichiers maximum par jour.",
                    {
                        "limit": settings.MESSAGE_MAX_FILES_PER_DAY,
                        "resets_at": resets_at.isoformat(),
                    },
                )
            if size + total_bytes > settings.MESSAGE_MAX_BYTES_PER_DAY:
                _, resets_at = day_bounds(now)
                raise MessageError(
                    "daily_volume_limit",
                    "Volume maximum de fichiers par jour atteint.",
                    {
                        "bytes_left": max(0, settings.MESSAGE_MAX_BYTES_PER_DAY - size),
                        "resets_at": resets_at.isoformat(),
                    },
                )
        message = Message.objects.create(
            conversation=conversation, sender=sender, author=author, text=text, order=order
        )
        # Le stockage des fichiers n'est pas transactionnel (contrairement aux lignes en
        # base, annulées par le `rollback` de `transaction.atomic()` en cas d'exception) :
        # tout fichier déjà écrit est donc supprimé explicitement si la suite échoue, pour ne
        # jamais laisser un fichier orphelin sur le disque.
        written: list[MessageAttachment] = []
        try:
            for position, (uploaded, kind) in enumerate(validated):
                attachment = MessageAttachment(
                    message=message, kind=kind, size_bytes=uploaded.size, position=position
                )
                attachment.file.save(uploaded.name, uploaded, save=True)
                written.append(attachment)
            if written:
                # Compatibilité (ancienne route `messages/<id>/file`, A-6) : pointe vers le
                # même fichier que la première pièce jointe, sans second téléversement (chaîne
                # de stockage identique, comme la migration `0004_copy_legacy_attachments`).
                message.attachment = written[0].file.name
                message.attachment_kind = written[0].kind
                message.save(update_fields=["attachment", "attachment_kind"])
            conversation.last_message_at = message.created_at
            conversation.save(update_fields=["last_message_at", "updated_at"])
        except Exception:
            for attachment in written:
                attachment.file.delete(save=False)
            raise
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
