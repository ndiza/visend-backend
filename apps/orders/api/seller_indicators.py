"""Indicateurs du vendeur (DEC-103) : uniquement ses propres commandes."""

import math

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsSeller
from apps.logistics.models import DeliveryAttempt
from apps.orders.models import Order
from apps.subscriptions.selectors import catalog_access_for


class SellerIndicatorsSerializer(serializers.Serializer):
    orders_this_month = serializers.IntegerField()
    orders_attempted = serializers.IntegerField()
    orders_delivered = serializers.IntegerField()
    delivery_success_percent = serializers.IntegerField(allow_null=True)
    subscription_days_left = serializers.IntegerField(allow_null=True)


def seller_indicators(seller, now=None) -> dict:
    """Taux de livraison réussie : parmi les commandes qui ont eu au moins une tentative de
    livraison, part de celles livrées en tout ou en partie (même base que le taux de refus,
    DEC-85). Jours restants : jusqu'à la fin de la période payée, arrondis au jour supérieur.
    """
    now = now or timezone.now()
    orders = Order.objects.filter(seller=seller)
    local = timezone.localtime(now)
    attempted = orders.filter(delivery_attempts__isnull=False).distinct().count()
    delivered = (
        orders.filter(delivery_attempts__outcome=DeliveryAttempt.Outcome.DELIVERED)
        .distinct()
        .count()
    )
    access = catalog_access_for(seller, now)
    days_left = None
    if access.ends_at is not None:
        days_left = max(0, math.ceil((access.ends_at - now).total_seconds() / 86_400))
    return {
        "orders_this_month": orders.filter(
            created_at__year=local.year, created_at__month=local.month
        ).count(),
        "orders_attempted": attempted,
        "orders_delivered": delivered,
        "delivery_success_percent": round(100 * delivered / attempted) if attempted else None,
        "subscription_days_left": days_left,
    }


class SellerIndicatorsView(APIView):
    permission_classes = [IsSeller]

    @extend_schema(responses=SellerIndicatorsSerializer)
    def get(self, request):
        data = seller_indicators(request.user.seller_profile)
        return Response(SellerIndicatorsSerializer(data).data)
