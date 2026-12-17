"""Abonnements vus par l'admin (SC-39) : historique et activation manuelle (DEC-71)."""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole
from apps.subscriptions.api.views import QuoteSerializer
from apps.subscriptions.models import Subscription, SubscriptionPlan, TrainingLink
from apps.subscriptions.periods import quotes_for
from apps.subscriptions.selectors import catalog_access_for
from apps.subscriptions.services import METHODS, SubscriptionError, activate_subscription


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = SubscriptionPlan
        fields = ["level", "price_xof"]


class SubscriptionRowSerializer(serializers.ModelSerializer):
    level = serializers.IntegerField(source="plan.level")
    payments = serializers.SerializerMethodField()

    class Meta:
        model = Subscription
        fields = [
            "level",
            "price_xof",
            "starts_at",
            "ends_at",
            "status",
            "replaced_at",
            "created_at",
            "payments",
        ]

    def get_payments(self, sub) -> list[dict]:
        return [
            {
                "amount_xof": p.amount_xof,
                # DEC-178 : frais et total payé si enregistrés (MoneyFusion) ; aucun frais
                # pour l'activation manuelle ou les autres prestataires.
                "fee_xof": p.fee_xof or 0,
                "total_xof": p.total_xof if p.total_xof is not None else p.amount_xof,
                "provider": p.provider,
                "reference": p.provider_reference,
                "paid_at": p.paid_at,
            }
            for p in sub.payments.order_by("created_at")
        ]


class ActivateSerializer(serializers.Serializer):
    level = serializers.IntegerField()
    months = serializers.IntegerField(min_value=1, max_value=12)
    start = serializers.ChoiceField(["now", "after_current", "upgrade"])
    method = serializers.ChoiceField(list(METHODS))
    reference = serializers.CharField(max_length=128)


class AdminPlansView(APIView):
    permission_classes = [IsAdminRole]

    @extend_schema(responses=PlanSerializer(many=True))
    def get(self, request):
        plans = SubscriptionPlan.objects.filter(is_active=True).order_by("level")
        return Response(PlanSerializer(plans, many=True).data)


class AdminSellerSubscriptionsView(APIView):
    """Historique des abonnements d'un vendeur et activation ou prolongation à la main."""

    permission_classes = [IsAdminRole]

    def _seller(self, public_id):
        return SellerProfile.objects.filter(public_id=public_id).first()

    def _body(self, seller):
        access = catalog_access_for(seller)
        history = seller.subscriptions.select_related("plan").order_by("-starts_at", "-id")
        # DEC-168 : prix de chaque niveau pour ce vendeur, montée au prorata comprise.
        # DEC-178 : jamais de frais pour l'activation manuelle par l'admin.
        options = quotes_for(seller, timezone.now())
        for row in options:
            row["payment_fee_xof"] = 0
            row["total_to_pay_xof"] = row["amount_due_xof"]
        return {
            "current": {
                "level": access.level,
                "state": access.subscription_state,
                "ends_at": access.ends_at,
                "grace_until": access.grace_until,
            },
            "history": SubscriptionRowSerializer(history, many=True).data,
            "options": QuoteSerializer(options, many=True).data,
        }

    @extend_schema(responses=dict)
    def get(self, request, public_id):
        seller = self._seller(public_id)
        if seller is None:
            return error_response(request, 404, "not_found", "Vendeur introuvable.")
        return Response(self._body(seller))

    @extend_schema(request=ActivateSerializer, responses=dict)
    def post(self, request, public_id):
        seller = self._seller(public_id)
        if seller is None:
            return error_response(request, 404, "not_found", "Vendeur introuvable.")
        payload = ActivateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            activate_subscription(seller, admin=request.user, **payload.validated_data)
        except SubscriptionError as exc:
            code = 409 if exc.code == "payment_pending" else 400
            return error_response(request, code, exc.code, exc.message, exc.details)
        return Response(self._body(seller), status=status.HTTP_201_CREATED)


# --- Liste de tous les abonnements (SC-39)

STATES = ("none", "trial", "active", "grace", "expired")  # même ordre que /seller/access


class _LastPayment(serializers.Serializer):
    amount_xof = serializers.IntegerField()
    provider = serializers.CharField()
    reference = serializers.CharField()
    paid_at = serializers.DateTimeField(allow_null=True)


class SubscriptionListRowSerializer(serializers.Serializer):
    seller_id = serializers.UUIDField()
    full_name = serializers.CharField()
    phone = serializers.CharField()
    seller_status = serializers.CharField()
    level = serializers.IntegerField(allow_null=True)
    state = serializers.ChoiceField(STATES)
    ends_at = serializers.DateTimeField(allow_null=True)
    grace_until = serializers.DateTimeField(allow_null=True)
    paid_until = serializers.DateTimeField(
        allow_null=True, help_text="Fin de la dernière période payée, prolongations comprises"
    )
    last_payment = _LastPayment(allow_null=True)


def subscription_rows(state: str = "") -> list[dict]:
    from apps.subscriptions.models import SubscriptionPayment
    from apps.subscriptions.selectors import _PAID_STATUSES

    sellers = SellerProfile.objects.filter(
        status__in=[SellerProfile.Status.APPROVED, SellerProfile.Status.SUSPENDED]
    ).order_by("full_name")
    rows = []
    for seller in sellers:
        access = catalog_access_for(seller)
        if state and access.subscription_state != state:
            continue
        paid = (
            Subscription.objects.filter(seller=seller, status__in=_PAID_STATUSES)
            .exclude(ends_at=None)
            .order_by("-ends_at", "-starts_at")
            .first()
        )
        payment = (
            SubscriptionPayment.objects.filter(subscription__seller=seller, status="succeeded")
            .order_by("-paid_at", "-id")
            .first()
        )
        rows.append(
            {
                "seller_id": seller.public_id,
                "full_name": seller.full_name,
                "phone": seller.phone,
                "seller_status": seller.status,
                "level": access.level,
                "state": access.subscription_state,
                "ends_at": access.ends_at,
                "grace_until": access.grace_until,
                "paid_until": paid.ends_at if paid else None,
                "last_payment": {
                    "amount_xof": payment.amount_xof,
                    "provider": payment.provider,
                    "reference": payment.provider_reference,
                    "paid_at": payment.paid_at,
                }
                if payment
                else None,
            }
        )
    # Les échéances les plus proches d'abord ; sans abonnement à la fin.
    rows.sort(key=lambda r: (r["ends_at"] is None, r["ends_at"] or 0, r["full_name"]))
    return rows


class AdminSubscriptionListView(APIView):
    permission_classes = [IsAdminRole]

    @extend_schema(
        parameters=[OpenApiParameter("state", str, enum=list(STATES), description="Filtre")],
        responses=SubscriptionListRowSerializer(many=True),
    )
    def get(self, request):
        state = request.query_params.get("state", "")
        return Response(
            SubscriptionListRowSerializer(
                subscription_rows(state if state in STATES else ""), many=True
            ).data
        )


class AdminTrainingLinkSerializer(serializers.ModelSerializer):
    level = serializers.PrimaryKeyRelatedField(queryset=SubscriptionPlan.objects.all())
    url = serializers.URLField(max_length=500)

    class Meta:
        model = TrainingLink
        fields = ["id", "level", "title", "url", "position", "is_active", "updated_at"]
        read_only_fields = ["id", "updated_at"]

    def validate_url(self, value: str) -> str:
        if not value.lower().startswith(("https://", "http://")):
            raise serializers.ValidationError("Indiquez un lien qui commence par https://.")
        return value


class AdminTrainingLinkViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Liens de formation par niveau (DEC-141). Ni argent ni stock : pas de journal (DEC-97)."""

    permission_classes = [IsAdminRole]
    serializer_class = AdminTrainingLinkSerializer
    queryset = TrainingLink.objects.order_by("level", "position", "id")
    pagination_class = None
    http_method_names = ["get", "post", "patch", "delete"]
