"""Commandes côté vendeur. Le vendeur vient toujours de la session (isolation, MISSION §8)."""

from uuid import UUID

from django.db.models import Count, Prefetch, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.core.exceptions import error_response
from apps.core.permissions import IsSeller
from apps.orders.api.serializers import (
    OrderCreateSerializer,
    OrderQuoteInputSerializer,
    OrderQuoteSerializer,
    SellerOrderDetailSerializer,
    SellerOrderSerializer,
)
from apps.orders.models import Order, OrderStatusEvent, strip_order_code_prefix
from apps.orders.services import (
    SELLER_CHOICES,
    CustomerInfo,
    OrderError,
    OrderLineRequest,
    cancel_order_by_seller,
    create_order,
    quote_order,
    seller_missing_choice,
)


class MissingChoiceSerializer(serializers.Serializer):
    choice = serializers.ChoiceField(choices=SELLER_CHOICES)


_ERROR_STATUS = {
    "ordering_not_allowed": status.HTTP_403_FORBIDDEN,
    "account_suspended": status.HTTP_403_FORBIDDEN,
    "insufficient_stock": status.HTTP_409_CONFLICT,
    "cancellation_not_allowed": status.HTTP_409_CONFLICT,
    "invalid_transition": status.HTTP_409_CONFLICT,
    "not_found": status.HTTP_404_NOT_FOUND,
    "amount_mismatch": status.HTTP_409_CONFLICT,
    "already_remitted": status.HTTP_409_CONFLICT,
}


def _order_error(request, exc: OrderError) -> Response:
    return error_response(
        request,
        _ERROR_STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST),
        exc.code,
        exc.message,
        exc.details,
    )


@extend_schema(
    parameters=[
        OpenApiParameter("status", str, description="Filtrer par étape"),
        OpenApiParameter("search", str, description="Nom ou téléphone du client"),
    ]
)
class SellerOrderViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsSeller]
    lookup_field = "public_id"
    lookup_value_converter = "uuid"

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # génération du schéma OpenAPI
            return Order.objects.none()
        queryset = (
            Order.objects.filter(seller=self.request.user.seller_profile)
            .select_related("delivery_city", "commission")
            .prefetch_related(
                "items__product",
                Prefetch(
                    "status_events", queryset=OrderStatusEvent.objects.order_by("created_at", "id")
                ),
            )
            .order_by("-created_at", "-id")
        )
        wanted = self.request.query_params.get("status")
        if wanted:
            queryset = queryset.filter(status=wanted)
        search = self.request.query_params.get("search", "").strip()
        if search:
            digits = "".join(c for c in search if c.isdigit())
            match = Q(customer_name__icontains=search)
            code = strip_order_code_prefix(search)
            if len(code) >= 4:  # code de commande (DEC-98), avec ou sans « AD- » / « VS- »
                match |= Q(code__icontains=code)
            if len(digits) >= 4:  # un bout de numéro suffit : « 4567 » retrouve +221761234567
                match |= Q(customer_phone__contains=digits) | Q(customer_phone_2__contains=digits)
            queryset = queryset.filter(match)
        return queryset

    @extend_schema(
        parameters=[],
        responses=inline_serializer(
            name="SellerOrderCounts",
            many=True,
            fields={
                "status": serializers.CharField(),
                "label": serializers.CharField(),
                "count": serializers.IntegerField(),
            },
        ),
    )
    @action(detail=False, methods=["get"])
    def summary(self, request):
        """Nombre de commandes du vendeur par étape, pour l'accueil (SC-11). Étapes vides omises."""
        counts = dict(
            Order.objects.filter(seller=request.user.seller_profile)
            .values_list("status")
            .annotate(n=Count("id"))
            .values_list("status", "n")
        )
        return Response(
            [
                {"status": value, "label": label, "count": counts[value]}
                for value, label in Order.Status.choices
                if counts.get(value)
            ]
        )

    def get_serializer_class(self):
        if self.action == "create":
            return OrderCreateSerializer
        if self.action == "retrieve":
            return SellerOrderDetailSerializer
        return SellerOrderSerializer

    @extend_schema(
        request=OrderCreateSerializer,
        responses={201: SellerOrderDetailSerializer, 200: SellerOrderDetailSerializer},
        parameters=[
            OpenApiParameter(
                "Idempotency-Key",
                UUID,
                OpenApiParameter.HEADER,
                description="Une double soumission avec la même clé ne crée qu'une commande",
            )
        ],
    )
    def create(self, request, *args, **kwargs):
        raw_key = request.headers.get("Idempotency-Key")
        try:
            key = UUID(raw_key) if raw_key else None
        except ValueError:
            return error_response(
                request, 400, "invalid_idempotency_key", "Clé d'idempotence invalide."
            )
        payload = OrderCreateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            result = create_order(
                seller=request.user.seller_profile,
                lines=[OrderLineRequest(i["product_id"], i["quantity"]) for i in data["items"]],
                customer=CustomerInfo(**data["customer"]),
                delivery_city_id=data["delivery_city_id"],
                client_confirmed=data["client_confirmed"],
                idempotency_key=key,
            )
        except OrderError as exc:
            return _order_error(request, exc)
        body = SellerOrderDetailSerializer(result.order).data
        return Response(
            body, status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
        )

    @extend_schema(request=OrderQuoteInputSerializer, responses=OrderQuoteSerializer)
    @action(detail=False, methods=["post"])
    def quote(self, request):
        """Récapitulatif avant validation : total à annoncer, commission, stock (SC-14, DEC-55).

        Ne crée rien et ne réserve rien. Montants identiques à ceux de la commande créée.
        """
        payload = OrderQuoteInputSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            quote = quote_order(
                seller=request.user.seller_profile,
                lines=[OrderLineRequest(i["product_id"], i["quantity"]) for i in data["items"]],
                delivery_city_id=data["delivery_city_id"],
            )
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(OrderQuoteSerializer(quote).data)

    @extend_schema(request=None, responses=SellerOrderDetailSerializer)
    @action(detail=True, methods=["post"])
    def cancel(self, request, public_id=None):
        order = self.get_object()  # 404 si la commande n'appartient pas au vendeur
        try:
            order = cancel_order_by_seller(request.user.seller_profile, order)
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(SellerOrderDetailSerializer(order).data)

    @extend_schema(request=MissingChoiceSerializer, responses=SellerOrderDetailSerializer)
    @action(detail=True, methods=["post"], url_path="missing-choice")
    def missing_choice(self, request, public_id=None):
        """DEC-99 : produit manquant, le vendeur envoie le reste ou annule toute la commande."""
        order = self.get_object()
        payload = MissingChoiceSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            order = seller_missing_choice(
                request.user.seller_profile, order, payload.validated_data["choice"]
            )
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(SellerOrderDetailSerializer(order).data)
