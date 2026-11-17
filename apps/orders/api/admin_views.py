"""File des commandes côté admin (F-ORD-04, SC-34, DEC-26, DEC-52, DEC-64, DEC-65).

Ici : confirmer, préparer, expédier (choix du livreur ou du transporteur), annuler. La livraison,
l'encaissement et les paiements passent par les écrans de livraison (étape A4b).
"""

from django.db import transaction
from django.db.models import F
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.services import record
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole
from apps.logistics.models import DeliveryAttempt
from apps.logistics.services import (
    confirm_cash_remittance,
    confirm_mobile_payment,
    confirm_refused_return,
    record_delivery,
)
from apps.orders.api.serializers import SellerOrderDetailSerializer
from apps.orders.api.views import _order_error
from apps.orders.models import Order
from apps.orders.services import OrderError, cancel_order_by_admin, transition

S = Order.Status
ADMIN_STEPS = {S.CONFIRMED, S.PREPARING, S.SHIPPING, S.CANCELLED, S.RETURNED}


class AdminOrderSerializer(SellerOrderDetailSerializer):
    seller = serializers.SerializerMethodField()
    carrier = serializers.SerializerMethodField()

    refused_return_pending = serializers.BooleanField(read_only=True)

    class Meta(SellerOrderDetailSerializer.Meta):
        fields = [
            *SellerOrderDetailSerializer.Meta.fields,
            "seller",
            "carrier",
            "refused_return_pending",
            "refused_returned_at",
        ]

    def get_seller(self, order) -> dict:
        return {"id": str(order.seller.public_id), "full_name": order.seller.full_name}

    def get_carrier(self, order) -> dict:
        return {"kind": order.carrier_kind, "name": order.carrier_name}


class KeptLineSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=0)


class DeliverySerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(DeliveryAttempt.Outcome.choices)
    kept = KeptLineSerializer(many=True, required=False)
    amount_collected_xof = serializers.IntegerField(min_value=0, required=False)
    note = serializers.CharField(max_length=255, required=False, allow_blank=True)


class MobilePaymentSerializer(serializers.Serializer):
    wallet = serializers.ChoiceField(["wave", "orange_money"])
    provider_reference = serializers.CharField(max_length=128)
    amount_xof = serializers.IntegerField(min_value=1)


class TransitionSerializer(serializers.Serializer):
    to_status = serializers.ChoiceField(sorted(ADMIN_STEPS))
    carrier_kind = serializers.ChoiceField(Order.CarrierKind.choices, required=False)
    carrier_name = serializers.CharField(max_length=150, required=False, allow_blank=True)


@extend_schema(
    parameters=[
        OpenApiParameter("status", str, description="Filtrer par étape"),
        OpenApiParameter("zone", str, enum=["dakar", "outside"], description="Dakar ou hors Dakar"),
        OpenApiParameter("seller", str, description="Identifiant public du vendeur"),
        OpenApiParameter(
            "refused_return_pending",
            str,
            enum=["true"],
            description="Produits refusés (livraison partielle) attendus au dépôt",
        ),
    ]
)
class AdminOrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsAdminRole]
    serializer_class = AdminOrderSerializer
    lookup_field = "public_id"
    lookup_value_converter = "uuid"

    def get_queryset(self):
        queryset = (
            Order.objects.select_related("seller", "delivery_city")
            .prefetch_related("items__product", "status_events")
            .order_by("created_at", "id")  # file de travail : les plus anciennes d'abord
        )
        params = self.request.query_params
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("zone") in ("dakar", "outside"):
            queryset = queryset.filter(is_dakar=params["zone"] == "dakar")
        if params.get("seller"):
            queryset = queryset.filter(seller__public_id=params["seller"])
        if params.get("refused_return_pending") == "true":
            # DEC-91 : produits refusés attendus au dépôt.
            queryset = queryset.filter(
                refused_returned_at__isnull=True,
                items__quantity_kept__lt=F("items__quantity"),
            ).distinct()
        return queryset

    @extend_schema(request=TransitionSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"])
    def transitions(self, request, public_id=None):
        order = self.get_object()
        payload = TransitionSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        target = payload.validated_data["to_status"]
        before = {"status": order.status}
        kind = payload.validated_data.get("carrier_kind")
        if target == S.SHIPPING and not kind:
            return error_response(
                request,
                400,
                "carrier_required",
                "Choisissez le livreur VISEND ou un transporteur extérieur (DEC-52).",
            )
        try:
            # Une seule transaction : si l'étape est refusée, le transporteur n'est pas enregistré.
            with transaction.atomic():
                if target == S.CANCELLED:
                    order = cancel_order_by_admin(order, admin=request.user)
                else:
                    if target == S.SHIPPING:
                        order.carrier_kind = kind
                        order.carrier_name = payload.validated_data.get("carrier_name", "")
                        order.save(update_fields=["carrier_kind", "carrier_name", "updated_at"])
                    order = transition(order, target, actor=request.user)
                record(
                    request.user,
                    "order.transition",
                    order,
                    before=before,
                    after={"status": order.status},
                )
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(AdminOrderSerializer(order).data)

    # --- Livraison et encaissement (étape A4b, SC-35, SC-36) ------------------------------

    def _act(self, request, func, action_name, **kwargs):
        order = self.get_object()
        before = {"status": order.status}
        try:
            with transaction.atomic():
                order = func(order, admin=request.user, **kwargs)
                record(
                    request.user, action_name, order, before=before, after={"status": order.status}
                )
        except OrderError as exc:
            return _order_error(request, exc)
        order.refresh_from_db()
        return Response(AdminOrderSerializer(order).data)

    @extend_schema(request=DeliverySerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"])
    def delivery(self, request, public_id=None):
        payload = DeliverySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        return self._act(
            request,
            record_delivery,
            "order.delivery_recorded",
            outcome=data["outcome"],
            kept={k["product_id"]: k["quantity"] for k in data.get("kept", [])},
            amount_collected_xof=data.get("amount_collected_xof"),
            note=data.get("note", ""),
        )

    @extend_schema(request=None, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="cash-remittance")
    def cash_remittance(self, request, public_id=None):
        return self._act(request, confirm_cash_remittance, "order.cash_remitted")

    @extend_schema(request=None, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="refused-return")
    def refused_return(self, request, public_id=None):
        """DEC-91 : les produits refusés lors d'une livraison partielle sont revenus au dépôt."""
        return self._act(request, confirm_refused_return, "order.refused_returned")

    @extend_schema(request=MobilePaymentSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="mobile-payment")
    def mobile_payment(self, request, public_id=None):
        payload = MobilePaymentSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        return self._act(
            request,
            confirm_mobile_payment,
            "order.mobile_payment_confirmed",
            **payload.validated_data,
        )
