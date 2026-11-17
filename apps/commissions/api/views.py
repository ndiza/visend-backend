"""Commissions et versements : côté admin (SC-38) et côté vendeur (SC-17)."""

from django.db.models import Min, Sum
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import record
from apps.commissions.models import Commission, Payout
from apps.commissions.services import (
    CommissionError,
    create_payout,
    mark_payout_failed,
    mark_payout_succeeded,
    outstanding_charges_xof,
)
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole, IsSeller


def _error(request, exc: CommissionError):
    return error_response(request, status.HTTP_409_CONFLICT, exc.code, exc.message, exc.details)


class CommissionSerializer(serializers.ModelSerializer):
    order_id = serializers.UUIDField(source="order.public_id", read_only=True)
    seller = serializers.SerializerMethodField()
    net_xof = serializers.IntegerField(read_only=True)
    payout_id = serializers.UUIDField(
        source="payout.idempotency_key", read_only=True, allow_null=True
    )

    class Meta:
        model = Commission
        fields = [
            "id",
            "order_id",
            "seller",
            "amount_xof",
            "deducted_xof",
            "net_xof",
            "due_at",
            "status",
            "payout_id",
        ]

    def get_seller(self, c) -> dict:
        return {"id": str(c.seller.public_id), "full_name": c.seller.full_name}


class PayoutSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="idempotency_key", read_only=True)

    class Meta:
        model = Payout
        fields = [
            "id",
            "amount_xof",
            "provider",
            "provider_reference",
            "payout_wallet",
            "payout_phone",
            "status",
            "created_at",
            "completed_at",
        ]


# --- Admin


@extend_schema(parameters=[OpenApiParameter("status", str, description="due, approved, paid")])
class AdminCommissionViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Commissions triées par échéance (DEC-63) : les plus urgentes en tête."""

    permission_classes = [IsAdminRole]
    serializer_class = CommissionSerializer

    def get_queryset(self):
        queryset = Commission.objects.select_related("order", "seller", "payout").order_by(
            "due_at", "id"
        )
        wanted = self.request.query_params.get("status")
        return queryset.filter(status=wanted) if wanted else queryset


class PayoutCreateSerializer(serializers.Serializer):
    commission_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)


class PayoutReferenceSerializer(serializers.Serializer):
    provider_reference = serializers.CharField(max_length=128)


class AdminPayoutViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """DEC-62 : versement validé par l'admin, un par un ou par lot. Virement manuel (PD-08)."""

    permission_classes = [IsAdminRole]
    serializer_class = PayoutSerializer
    lookup_field = "idempotency_key"
    lookup_value_converter = "uuid"
    queryset = Payout.objects.order_by("-created_at", "-id")

    @extend_schema(request=PayoutCreateSerializer, responses={201: PayoutSerializer})
    def create(self, request):
        payload = PayoutCreateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        commissions = list(
            Commission.objects.filter(pk__in=payload.validated_data["commission_ids"])
        )
        try:
            payout = create_payout(commissions, admin=request.user)
        except CommissionError as exc:
            return _error(request, exc)
        record(request.user, "payout.approved", payout, after={"amount_xof": payout.amount_xof})
        return Response(PayoutSerializer(payout).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=PayoutReferenceSerializer, responses=PayoutSerializer)
    @action(detail=True, methods=["post"])
    def succeeded(self, request, idempotency_key=None):
        payload = PayoutReferenceSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            payout = mark_payout_succeeded(
                self.get_object(),
                admin=request.user,
                provider_reference=payload.validated_data["provider_reference"],
            )
        except CommissionError as exc:
            return _error(request, exc)
        record(
            request.user,
            "payout.succeeded",
            payout,
            after={"amount_xof": payout.amount_xof, "reference": payout.provider_reference},
        )
        return Response(PayoutSerializer(payout).data)

    @extend_schema(request=None, responses=PayoutSerializer)
    @action(detail=True, methods=["post"])
    def failed(self, request, idempotency_key=None):
        try:
            payout = mark_payout_failed(self.get_object(), admin=request.user)
        except CommissionError as exc:
            return _error(request, exc)
        record(request.user, "payout.failed", payout)
        return Response(PayoutSerializer(payout).data)


# --- Vendeur


class SellerCommissionViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsSeller]
    serializer_class = CommissionSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Commission.objects.none()
        return (
            Commission.objects.filter(seller=self.request.user.seller_profile)
            .select_related("order", "seller", "payout")
            .order_by("-created_at", "-id")
        )


class SellerCommissionSummaryView(APIView):
    """SC-17 : dues, versées, prochain versement, montant restant dû (DEC-85)."""

    permission_classes = [IsSeller]

    @extend_schema(
        responses=inline_serializer(
            name="CommissionSummary",
            fields={
                "due_xof": serializers.IntegerField(),
                "paid_xof": serializers.IntegerField(),
                "next_due_at": serializers.DateTimeField(allow_null=True),
                "outstanding_charges_xof": serializers.IntegerField(),
            },
        )
    )
    def get(self, request):
        seller = request.user.seller_profile
        mine = Commission.objects.filter(seller=seller)
        pending = mine.exclude(status=Commission.Status.PAID)
        due = sum(c.net_xof for c in pending)
        paid = mine.filter(status=Commission.Status.PAID).aggregate(
            total=Sum("amount_xof"), deducted=Sum("deducted_xof")
        )
        return Response(
            {
                "due_xof": due,
                "paid_xof": (paid["total"] or 0) - (paid["deducted"] or 0),
                "next_due_at": pending.aggregate(nxt=Min("due_at"))["nxt"],
                "outstanding_charges_xof": outstanding_charges_xof(seller),
            }
        )
