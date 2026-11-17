from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsSeller
from apps.subscriptions.models import SubscriptionPlan
from apps.subscriptions.selectors import catalog_access_for, renewal_reminder

_AccessSerializer = inline_serializer(
    name="SellerAccess",
    fields={
        "level": serializers.IntegerField(allow_null=True),
        "visibility_threshold_xof": serializers.IntegerField(allow_null=True),
        "subscription_state": serializers.ChoiceField(["none", "active", "grace", "expired"]),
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
