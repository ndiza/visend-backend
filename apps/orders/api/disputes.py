"""API des litiges (DEC-122) : le vendeur ouvre et suit, l'admin répond et clôt."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.exceptions import error_response
from apps.core.permissions import IsSeller, IsTeam
from apps.orders.disputes import close_dispute, open_dispute
from apps.orders.models import Dispute
from apps.orders.services import OrderError

_STATUS_CODES = {"not_found": 404, "dispute_after_suspension": 403}


def _error(request, exc: OrderError):
    return error_response(
        request, _STATUS_CODES.get(exc.code, 400), exc.code, exc.message, exc.details
    )


class DisputeSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    order_id = serializers.UUIDField(source="order.public_id", read_only=True)
    order_code = serializers.CharField(source="order.code", read_only=True)
    reason_label = serializers.CharField(source="get_reason_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = Dispute
        fields = [
            "id",
            "order_id",
            "order_code",
            "reason",
            "reason_label",
            "message",
            "status",
            "status_label",
            "admin_response",
            "created_at",
            "closed_at",
        ]


class AdminDisputeSerializer(DisputeSerializer):
    seller_id = serializers.UUIDField(source="seller.public_id", read_only=True)
    seller_name = serializers.CharField(source="seller.full_name", read_only=True)

    class Meta(DisputeSerializer.Meta):
        fields = [*DisputeSerializer.Meta.fields, "seller_id", "seller_name"]


class OpenDisputeSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    reason = serializers.CharField()
    message = serializers.CharField(allow_blank=True, max_length=1000)


class CloseDisputeSerializer(serializers.Serializer):
    status = serializers.CharField()
    response = serializers.CharField(allow_blank=True, max_length=1000)


class SellerDisputesView(APIView):
    """Litiges du vendeur connecté (isolation : jamais ceux d'un autre)."""

    permission_classes = [IsSeller]

    @extend_schema(responses=DisputeSerializer(many=True))
    def get(self, request):
        disputes = request.user.seller_profile.disputes.select_related("order")
        return Response(DisputeSerializer(disputes, many=True).data)

    @extend_schema(request=OpenDisputeSerializer, responses=DisputeSerializer)
    def post(self, request):
        payload = OpenDisputeSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            dispute = open_dispute(
                request.user.seller_profile,
                order_public_id=data["order_id"],
                reason=data["reason"],
                message=data["message"],
            )
        except OrderError as exc:
            return _error(request, exc)
        return Response(DisputeSerializer(dispute).data, status=status.HTTP_201_CREATED)


class AdminDisputesView(APIView):
    """File des litiges (les ouverts d'abord, les plus anciens en premier)."""

    permission_classes = [IsTeam]

    @extend_schema(
        parameters=[OpenApiParameter("status", str, enum=Dispute.Status.values)],
        responses=AdminDisputeSerializer(many=True),
    )
    def get(self, request):
        disputes = Dispute.objects.select_related("order", "seller").order_by("created_at", "id")
        wanted = request.query_params.get("status")
        if wanted in Dispute.Status.values:
            disputes = disputes.filter(status=wanted)
        return Response(AdminDisputeSerializer(disputes, many=True).data)


class AdminCloseDisputeView(APIView):
    permission_classes = [IsTeam]

    @extend_schema(request=CloseDisputeSerializer, responses=AdminDisputeSerializer)
    def post(self, request, public_id):
        dispute = Dispute.objects.filter(public_id=public_id).first()
        if dispute is None:
            return error_response(request, 404, "not_found", "Litige introuvable.")
        payload = CloseDisputeSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            closed = close_dispute(
                request.user,
                dispute,
                status=payload.validated_data["status"],
                response=payload.validated_data["response"],
            )
        except OrderError as exc:
            return _error(request, exc)
        return Response(AdminDisputeSerializer(closed).data)
