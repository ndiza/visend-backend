"""Page publique (SC-01, DEC-79, DEC-81, DEC-164) : niveaux et prix.

Sans connexion. DEC-164 : aucune donnée produit ne transite par cette route (plus d'aperçu de
produits). Jamais de stock, de prix de vente ni de prix d'achat.
"""

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.subscriptions.models import SubscriptionPlan


class _Plan(serializers.Serializer):
    level = serializers.IntegerField()
    price_xof = serializers.IntegerField()
    min_commission_xof = serializers.IntegerField(
        allow_null=True, help_text="DEC-136 : seuil affiché au public ; null au niveau 4"
    )


class PublicHomeSerializer(serializers.Serializer):
    plans = _Plan(many=True)


class PublicHomeView(APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(responses=PublicHomeSerializer)
    def get(self, request):
        plans = list(SubscriptionPlan.objects.filter(is_active=True).order_by("level"))
        return Response(
            PublicHomeSerializer(
                {
                    "plans": [
                        {
                            "level": p.level,
                            "price_xof": p.price_xof,
                            "min_commission_xof": p.min_commission_xof,
                        }
                        for p in plans
                    ],
                }
            ).data
        )
