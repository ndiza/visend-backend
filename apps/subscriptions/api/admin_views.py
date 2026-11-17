"""Abonnements vus par l'admin (SC-39) : historique et activation manuelle (DEC-71)."""

from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole
from apps.subscriptions.models import Subscription, SubscriptionPlan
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
        fields = ["level", "price_xof", "starts_at", "ends_at", "status", "created_at", "payments"]

    def get_payments(self, sub) -> list[dict]:
        return [
            {
                "amount_xof": p.amount_xof,
                "provider": p.provider,
                "reference": p.provider_reference,
                "paid_at": p.paid_at,
            }
            for p in sub.payments.order_by("created_at")
        ]


class ActivateSerializer(serializers.Serializer):
    level = serializers.IntegerField()
    months = serializers.IntegerField(min_value=1, max_value=12)
    start = serializers.ChoiceField(["now", "after_current"])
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
        return {
            "current": {
                "level": access.level,
                "state": access.subscription_state,
                "ends_at": access.ends_at,
                "grace_until": access.grace_until,
            },
            "history": SubscriptionRowSerializer(history, many=True).data,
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
            return error_response(request, 400, exc.code, exc.message, exc.details)
        return Response(self._body(seller), status=status.HTTP_201_CREATED)
