"""Messagerie vendeur ↔ équipe ADG : routes vendeur, routes admin, pièces jointes protégées."""

from pathlib import PurePosixPath

from django.conf import settings
from django.db.models import Count
from django.http import FileResponse, Http404
from django.urls import reverse
from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.catalog.models import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES
from apps.core.exceptions import error_response
from apps.core.file_signatures import content_type_for_extension
from apps.core.permissions import IsSeller, IsTeam, is_team
from apps.messaging.models import Conversation, Message, MessageAttachment
from apps.messaging.selectors import daily_usage, write_access
from apps.messaging.services import (
    MessageError,
    conversation_for,
    mark_read,
    send_message,
    unread_for_admin,
    unread_for_seller,
)

HISTORY = 300  # derniers messages affichés

# DEC-162 : 403 pour le seul refus lié à l'abonnement, 400 pour les autres (fichiers, quotas).
_ERROR_STATUS = {"messaging_subscribers_only": 403}


class AttachmentSerializer(serializers.Serializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    kind = serializers.CharField()
    url = serializers.SerializerMethodField()

    def get_url(self, attachment) -> str:
        return reverse("v1:message-attachment-file", kwargs={"public_id": attachment.public_id})


class MessageSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    attachment = serializers.SerializerMethodField()
    attachments = serializers.SerializerMethodField()
    order = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = [
            "id",
            "sender",
            "text",
            "attachment",
            "attachments",
            "order",
            "created_at",
            "read_at",
        ]

    def _attachments(self, message):
        # `prefetch_related("attachments")` (voir `_history`) alimente le cache du gestionnaire
        # lié : `.all()` le réutilise automatiquement, sans requête supplémentaire.
        return list(message.attachments.all())

    def get_attachment(self, message) -> dict | None:
        # Compatibilité (conception §3.5) : première pièce jointe, ou null. `attachments`
        # (ci-dessous) est la liste complète (DEC-162, plusieurs fichiers par message).
        attachments = self._attachments(message)
        if not attachments:
            return None
        return AttachmentSerializer(attachments[0]).data

    def get_attachments(self, message) -> list[dict]:
        return AttachmentSerializer(self._attachments(message), many=True).data

    def get_order(self, message) -> dict | None:
        if message.order is None:
            return None
        # Le nom du client et la date aident le vendeur à reconnaître la commande jointe.
        return {
            "id": str(message.order.public_id),
            "code": message.order.code,
            "customer_name": message.order.customer_name,
            "created_at": message.order.created_at.isoformat(),
        }


class SendSerializer(serializers.Serializer):
    """`files` (0 à N) n'est pas déclaré ici : au moins deux fichiers de même clé ne peuvent
    pas être représentés par un `FileField` DRF ; ils sont lus directement sur
    `request.FILES.getlist("files")` par `_send`. Le champ `file` (singulier, compatibilité)
    l'est de la même façon."""

    text = serializers.CharField(required=False, allow_blank=True, max_length=4_000)
    order_id = serializers.UUIDField(required=False, allow_null=True)


def _history(conversation):
    rows = list(
        conversation.messages.select_related("order")
        .prefetch_related("attachments")
        .order_by("-created_at", "-id")[:HISTORY]
    )
    return MessageSerializer(reversed(rows), many=True).data


def _send(request, seller, sender):
    # DEC-162 : seul un vendeur peut être privé d'écriture (H-18, admin et employé toujours
    # autorisés). Contrôlé ici (API), avant tout enregistrement : aucun message ni fichier
    # n'est créé, même par appel direct de l'API (`seller/messages`).
    if sender == Message.Sender.SELLER:
        access = write_access(seller)
        if not access.allowed:
            return error_response(
                request,
                403,
                "messaging_subscribers_only",
                "La messagerie est réservée aux vendeurs abonnés. Contactez-nous sur WhatsApp.",
                {"reason": access.reason},
            )
    payload = SendSerializer(data=request.data)
    payload.is_valid(raise_exception=True)
    data = payload.validated_data
    files = request.FILES.getlist("files")
    single = request.FILES.get("file")
    if single is not None:
        files = [*files, single]
    try:
        message = send_message(
            seller,
            author=request.user,
            sender=sender,
            text=data.get("text", ""),
            files=files,
            order_public_id=data.get("order_id"),
        )
    except MessageError as exc:
        status_code = _ERROR_STATUS.get(exc.code, 400)
        return error_response(request, status_code, exc.code, exc.message, exc.details)
    return Response(MessageSerializer(message).data, status=201)


class SellerMessagesView(APIView):
    """La discussion du vendeur avec l'équipe ADG. Lire marque les réponses de l'admin lues."""

    permission_classes = [IsSeller]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(responses=MessageSerializer(many=True))
    def get(self, request):
        conversation = conversation_for(request.user.seller_profile)
        mark_read(conversation, reader=Message.Sender.SELLER)
        return Response(_history(conversation))

    @extend_schema(request=SendSerializer, responses={201: MessageSerializer})
    def post(self, request):
        return _send(request, request.user.seller_profile, Message.Sender.SELLER)


_StatusSerializer = inline_serializer(
    "SellerMessagesStatus",
    {
        "can_write": serializers.BooleanField(),
        "reason": serializers.CharField(),
        "max_files_per_message": serializers.IntegerField(),
        "files_left_today": serializers.IntegerField(),
        "bytes_left_today": serializers.IntegerField(),
        "max_image_bytes": serializers.IntegerField(),
        "max_video_bytes": serializers.IntegerField(),
    },
)


class SellerMessagesStatusView(APIView):
    """DEC-162 : dit à l'écran s'il peut écrire, pourquoi sinon, et ce qu'il reste de quota."""

    permission_classes = [IsSeller]

    @extend_schema(responses=_StatusSerializer)
    def get(self, request):
        seller = request.user.seller_profile
        access = write_access(seller)
        count, size = daily_usage(seller, timezone.now())
        return Response(
            {
                "can_write": access.allowed,
                "reason": access.reason,
                "max_files_per_message": settings.MESSAGE_MAX_FILES_PER_MESSAGE,
                "files_left_today": max(0, settings.MESSAGE_MAX_FILES_PER_DAY - count),
                "bytes_left_today": max(0, settings.MESSAGE_MAX_BYTES_PER_DAY - size),
                "max_image_bytes": MAX_IMAGE_BYTES,
                "max_video_bytes": MAX_VIDEO_BYTES,
            }
        )


_Unread = inline_serializer("UnreadMessages", {"unread": serializers.IntegerField()})


class SellerUnreadView(APIView):
    permission_classes = [IsSeller]

    @extend_schema(responses=_Unread)
    def get(self, request):
        return Response({"unread": unread_for_seller(request.user.seller_profile)})


class ConversationRowSerializer(serializers.Serializer):
    seller_id = serializers.UUIDField()
    seller_name = serializers.CharField()
    seller_phone = serializers.CharField()
    last_text = serializers.CharField(allow_blank=True)
    last_sender = serializers.CharField()
    last_at = serializers.DateTimeField()
    unread = serializers.IntegerField()


def _preview(message, attachments: list[MessageAttachment]) -> str:
    """Aperçu de la liste des discussions : le texte, sinon un résumé des pièces jointes (au
    pluriel s'il y en a plusieurs, DEC-162)."""
    if message.text:
        return message.text
    if not attachments:
        return ""
    if len(attachments) == 1:
        return "📷 Photo" if attachments[0].kind == "image" else "🎬 Vidéo"
    kinds = {a.kind for a in attachments}
    if kinds == {"image"}:
        return f"📷 {len(attachments)} photos"
    if kinds == {"video"}:
        return f"🎬 {len(attachments)} vidéos"
    return f"📎 {len(attachments)} fichiers"


class AdminConversationsView(APIView):
    """Toutes les discussions, la plus récente en haut, avec le nombre de messages non lus."""

    permission_classes = [IsTeam]

    @extend_schema(responses=ConversationRowSerializer(many=True))
    def get(self, request):
        conversations = list(
            Conversation.objects.filter(last_message_at__isnull=False)
            .select_related("seller")
            .order_by("-last_message_at")
        )
        # Une requête pour le dernier message de chaque discussion (`DISTINCT ON`, Postgres),
        # une pour ses pièces jointes, une pour les non-lus : jamais une requête par ligne
        # affichée, quel que soit le nombre de discussions.
        last_messages = {
            message.conversation_id: message
            for message in (
                Message.objects.filter(conversation__in=conversations)
                .order_by("conversation_id", "-created_at", "-id")
                .distinct("conversation_id")
                .prefetch_related("attachments")
            )
        }
        unread_counts = dict(
            Message.objects.filter(
                conversation__in=conversations,
                sender=Message.Sender.SELLER,
                read_at__isnull=True,
            )
            .values("conversation_id")
            .annotate(n=Count("id"))
            .values_list("conversation_id", "n")
        )
        rows = []
        for conversation in conversations:
            last = last_messages.get(conversation.pk)
            if last is None:
                continue
            preview = _preview(last, list(last.attachments.all()))
            rows.append(
                {
                    "seller_id": conversation.seller.public_id,
                    "seller_name": conversation.seller.full_name,
                    "seller_phone": conversation.seller.phone,
                    "last_text": preview[:120],
                    "last_sender": last.sender,
                    "last_at": last.created_at,
                    "unread": unread_counts.get(conversation.pk, 0),
                }
            )
        return Response(ConversationRowSerializer(rows, many=True).data)


class AdminConversationView(APIView):
    """Une discussion vue par l'admin ; il répond au vendeur. Lire marque ses messages lus."""

    permission_classes = [IsTeam]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def _seller(self, public_id) -> SellerProfile:
        seller = SellerProfile.objects.filter(public_id=public_id).first()
        if seller is None:
            raise Http404
        return seller

    @extend_schema(responses=MessageSerializer(many=True))
    def get(self, request, public_id):
        conversation = conversation_for(self._seller(public_id))
        mark_read(conversation, reader=Message.Sender.ADMIN)
        return Response(_history(conversation))

    @extend_schema(request=SendSerializer, responses={201: MessageSerializer})
    def post(self, request, public_id):
        return _send(request, self._seller(public_id), Message.Sender.ADMIN)


class AdminUnreadView(APIView):
    permission_classes = [IsTeam]

    @extend_schema(responses=_Unread)
    def get(self, request):
        return Response({"unread": unread_for_admin()})


class MessageFileView(APIView):
    """Pièce jointe : visible par le vendeur de la discussion ou par l'admin, jamais par un
    autre vendeur (réponse « introuvable »)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    def get(self, request, public_id):
        message = Message.objects.select_related("conversation").filter(public_id=public_id).first()
        if message is None or not message.attachment:
            raise Http404
        user = request.user
        is_admin = is_team(user)  # admin ou employé (DEC-156)
        own = (
            hasattr(user, "seller_profile")
            and message.conversation.seller_id == user.seller_profile.pk
        )
        if not (is_admin or own):
            raise Http404
        filename = PurePosixPath(message.attachment.name).name
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        # Content-Type choisi côté serveur, depuis la liste blanche : jamais déduit du nom
        # de fichier (B1-08, B1-10). Un nom hors liste (donnée historique mal nommée) est
        # servi en téléchargement forcé, jamais interprété par le navigateur.
        content_type = content_type_for_extension(extension)
        disposition = "inline" if content_type else "attachment"
        response = FileResponse(
            message.attachment.open("rb"), content_type=content_type or "application/octet-stream"
        )
        response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        # B1-09 : empêche l'exécution de tout script, même si un navigateur ignorait le
        # Content-Type (sandbox interdit aussi le flux descendant, les formulaires, etc.).
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return response


class MessageAttachmentFileView(APIView):
    """Pièce jointe (DEC-162, `MessageAttachment`) : même contrôle d'accès que
    `MessageFileView`, par pièce jointe plutôt que par message (plusieurs par message)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    def get(self, request, public_id):
        attachment = (
            MessageAttachment.objects.select_related("message__conversation")
            .filter(public_id=public_id)
            .first()
        )
        if attachment is None or not attachment.file:
            raise Http404
        user = request.user
        is_admin = is_team(user)  # admin ou employé (DEC-156)
        own = (
            hasattr(user, "seller_profile")
            and attachment.message.conversation.seller_id == user.seller_profile.pk
        )
        if not (is_admin or own):
            raise Http404
        filename = PurePosixPath(attachment.file.name).name
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        content_type = content_type_for_extension(extension)
        disposition = "inline" if content_type else "attachment"
        response = FileResponse(
            attachment.file.open("rb"), content_type=content_type or "application/octet-stream"
        )
        response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return response
