"""File des commandes côté admin (F-ORD-04, SC-34, DEC-26, DEC-52, DEC-64, DEC-65).

Ici : confirmer, préparer, expédier (choix du livreur ou du transporteur), annuler. La livraison,
l'encaissement et les paiements passent par les écrans de livraison (étape A4b).
"""

from django.db import transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.services import record
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole
from apps.orders.api.serializers import SellerOrderDetailSerializer
from apps.orders.api.views import _order_error
from apps.orders.models import Order
from apps.orders.services import OrderError, cancel_order_by_admin, transition

S = Order.Status
ADMIN_STEPS = {S.CONFIRMED, S.PREPARING, S.SHIPPING, S.CANCELLED}


class AdminOrderSerializer(SellerOrderDetailSerializer):
    seller = serializers.SerializerMethodField()
    carrier = serializers.SerializerMethodField()

    class Meta(SellerOrderDetailSerializer.Meta):
        fields = [*SellerOrderDetailSerializer.Meta.fields, "seller", "carrier"]

    def get_seller(self, order) -> dict:
        return {"id": str(order.seller.public_id), "full_name": order.seller.full_name}

    def get_carrier(self, order) -> dict:
        return {"kind": order.carrier_kind, "name": order.carrier_name}


class TransitionSerializer(serializers.Serializer):
    to_status = serializers.ChoiceField(sorted(ADMIN_STEPS))
    carrier_kind = serializers.ChoiceField(Order.CarrierKind.choices, required=False)
    carrier_name = serializers.CharField(max_length=150, required=False, allow_blank=True)


@extend_schema(
    parameters=[
        OpenApiParameter("status", str, description="Filtrer par étape"),
        OpenApiParameter("zone", str, enum=["dakar", "outside"], description="Dakar ou hors Dakar"),
        OpenApiParameter("seller", str, description="Identifiant public du vendeur"),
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
