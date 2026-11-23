from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsSeller
from apps.subscriptions.models import Subscription, SubscriptionPlan
from apps.subscriptions.selectors import catalog_access_for, renewal_reminder

_AccessSerializer = inline_serializer(
    name="SellerAccess",
    fields={
        "level": serializers.IntegerField(allow_null=True),
        "visibility_threshold_xof": serializers.IntegerField(allow_null=True),
        "subscription_state": serializers.ChoiceField(
            ["none", "trial", "active", "grace", "expired"]
        ),
        "ends_at": serializers.DateTimeField(allow_null=True),
        "grace_until": serializers.DateTimeField(allow_null=True),
        "can_order": serializers.BooleanField(),
        "reason": serializers.CharField(),
        "renewal_reminder": serializers.ChoiceField(
            ["soon", "today"],
            allow_null=True,
            help_text="Rappel : 3 jours avant l'échéance ou le jour même (DEC-71)",
        ),
        "can_upgrade": serializers.BooleanField(
            help_text="Un niveau supérieur existe : encart « Passez au niveau supérieur » (DEC-83)"
        ),
    },
)


class SellerAccessView(APIView):
    """État d'accès du vendeur, pour les bannières de l'interface (DEC-70, DEC-73, DEC-75)."""

    permission_classes = [IsSeller]

    @extend_schema(responses=_AccessSerializer)
    def get(self, request):
        access = catalog_access_for(request.user.seller_profile)
        return Response(
            {
                "level": access.level,
                "visibility_threshold_xof": access.visibility_threshold_xof,
                "subscription_state": access.subscription_state,
                "ends_at": access.ends_at,
                "grace_until": access.grace_until,
                "can_order": access.can_order,
                "reason": access.reason,
                "renewal_reminder": renewal_reminder(access),
                # DEC-83 : l'encart disparaît au niveau le plus haut (aucun produit nommé).
                "can_upgrade": access.level is not None
                and SubscriptionPlan.objects.filter(
                    is_active=True, level__gt=access.level
                ).exists(),
            }
        )


class SellerSubscriptionRowSerializer(serializers.ModelSerializer):
    """Une ligne de l'historique de facturation du vendeur (sans référence interne)."""

    level = serializers.IntegerField(source="plan.level")
    payments = serializers.SerializerMethodField()

    class Meta:
        model = Subscription
        fields = ["level", "price_xof", "starts_at", "ends_at", "status", "payments"]

    def get_payments(self, sub) -> list[dict]:
        return [
            {"amount_xof": p.amount_xof, "provider": p.provider, "paid_at": p.paid_at}
            for p in sub.payments.filter(status="succeeded").order_by("created_at")
        ]


class SellerSubscriptionHistoryView(APIView):
    """Historique de facturation du vendeur connecté (page « Mon abonnement »).

    Isolation : uniquement les abonnements de ``request.user`` ; aucun identifiant en entrée.
    """

    permission_classes = [IsSeller]

    @extend_schema(responses=SellerSubscriptionRowSerializer(many=True))
    def get(self, request):
        history = (
            request.user.seller_profile.subscriptions.select_related("plan")
            .prefetch_related("payments")
            .order_by("-starts_at", "-id")
        )
        return Response(SellerSubscriptionRowSerializer(history, many=True).data)
