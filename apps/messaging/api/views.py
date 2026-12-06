"""Messagerie vendeur ↔ équipe ADG : routes vendeur, routes admin, pièces jointes protégées."""

from pathlib import PurePosixPath

from django.http import FileResponse, Http404
from django.urls import reverse
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.core.exceptions import error_response
from apps.core.file_signatures import content_type_for_extension
from apps.core.permissions import IsSeller, IsTeam, is_team
from apps.messaging.models import Conversation, Message
from apps.messaging.services import (
    MessageError,
    conversation_for,
    mark_read,
    send_message,
    unread_for_admin,
    unread_for_seller,
)

HISTORY = 300  # derniers messages affichés


class MessageSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    attachment = serializers.SerializerMethodField()
    order = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = ["id", "sender", "text", "attachment", "order", "created_at", "read_at"]

    def get_attachment(self, message) -> dict | None:
        if not message.attachment:
            return None
        return {
            "kind": message.attachment_kind,
            "url": reverse("v1:message-file", kwargs={"public_id": message.public_id}),
        }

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
    text = serializers.CharField(required=False, allow_blank=True, max_length=4_000)
    file = serializers.FileField(required=False)
    order_id = serializers.UUIDField(required=False, allow_null=True)


def _history(conversation):
    rows = list(
        conversation.messages.select_related("order").order_by("-created_at", "-id")[:HISTORY]
    )
    return MessageSerializer(reversed(rows), many=True).data


def _send(request, seller, sender):
    payload = SendSerializer(data=request.data)
    payload.is_valid(raise_exception=True)
    data = payload.validated_data
    try:
        message = send_message(
            seller,
            author=request.user,
            sender=sender,
            text=data.get("text", ""),
            file=data.get("file"),
            order_public_id=data.get("order_id"),
        )
    except MessageError as exc:
        return error_response(request, 400, exc.code, exc.message)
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


class AdminConversationsView(APIView):
    """Toutes les discussions, la plus récente en haut, avec le nombre de messages non lus."""

    permission_classes = [IsTeam]

    @extend_schema(responses=ConversationRowSerializer(many=True))
    def get(self, request):
        rows = []
        conversations = (
            Conversation.objects.filter(last_message_at__isnull=False)
            .select_related("seller")
            .order_by("-last_message_at")
        )
        for conversation in conversations:
            last = conversation.messages.order_by("-created_at", "-id").first()
            if last is None:
                continue
            preview = last.text or ("📷 Photo" if last.attachment_kind == "image" else "🎬 Vidéo")
            rows.append(
                {
                    "seller_id": conversation.seller.public_id,
                    "seller_name": conversation.seller.full_name,
                    "seller_phone": conversation.seller.phone,
                    "last_text": preview[:120],
                    "last_sender": last.sender,
                    "last_at": last.created_at,
                    "unread": conversation.messages.filter(
                        sender=Message.Sender.SELLER, read_at__isnull=True
                    ).count(),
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
