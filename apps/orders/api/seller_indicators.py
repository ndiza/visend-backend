"""Indicateurs du vendeur (DEC-103) : uniquement ses propres commandes."""

import math
from datetime import timedelta

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsSeller
from apps.logistics.models import DeliveryAttempt
from apps.orders.models import Order, OrderItem
from apps.subscriptions.selectors import catalog_access_for


class SellerIndicatorsSerializer(serializers.Serializer):
    orders_this_month = serializers.IntegerField()
    orders_attempted = serializers.IntegerField()
    orders_delivered = serializers.IntegerField()
    delivery_success_percent = serializers.IntegerField(allow_null=True)
    last_30_days_attempted = serializers.IntegerField()
    last_30_days_delivered = serializers.IntegerField()
    last_30_days_success_percent = serializers.IntegerField(allow_null=True)
    subscription_days_left = serializers.IntegerField(allow_null=True)
    sales_this_month_xof = serializers.IntegerField(
        help_text="Produits des commandes du mois (hors annulées), quantités gardées si livrées"
    )
    commission_this_month_xof = serializers.IntegerField(
        help_text="Commission estimée de ces mêmes commandes (bénéfice estimé du vendeur)"
    )
    orders_trend_percent = serializers.IntegerField(allow_null=True)
    sales_trend_percent = serializers.IntegerField(allow_null=True)
    commission_trend_percent = serializers.IntegerField(allow_null=True)


def _rate(orders) -> tuple[int, int]:
    attempted = orders.filter(delivery_attempts__isnull=False).distinct().count()
    delivered = (
        orders.filter(delivery_attempts__outcome=DeliveryAttempt.Outcome.DELIVERED)
        .distinct()
        .count()
    )
    return attempted, delivered


def _percent(part: int, whole: int) -> int | None:
    return round(100 * part / whole) if whole else None


def _trend(current: int, previous: int) -> int | None:
    """Évolution par rapport au mois précédent, en % entier ; None sans base de comparaison."""
    return round(100 * (current - previous) / previous) if previous else None


def _month_totals(orders, year: int, month: int) -> tuple[int, int, int]:
    """Nombre de commandes, ventes et commission estimée d'un mois (commandes annulées exclues).

    Quantité retenue : la quantité gardée une fois la livraison saisie, sinon la quantité à
    livrer (commandée moins manquante). Entiers XOF uniquement.
    """
    month_orders = orders.filter(created_at__year=year, created_at__month=month).exclude(
        status=Order.Status.CANCELLED
    )
    sales = commission = 0
    for item in OrderItem.objects.filter(order__in=month_orders):
        quantity = item.quantity_kept if item.quantity_kept is not None else item.effective_quantity
        sales += item.unit_price_xof * quantity
        commission += item.unit_commission_xof * quantity
    return month_orders.count(), sales, commission


def seller_indicators(seller, now=None) -> dict:
    """Taux de livraison réussie : parmi les commandes qui ont eu au moins une tentative de
    livraison, part de celles livrées en tout ou en partie (même base que le taux de refus,
    DEC-85). Jours restants : jusqu'à la fin de la période payée, arrondis au jour supérieur.
    """
    now = now or timezone.now()
    orders = Order.objects.filter(seller=seller)
    local = timezone.localtime(now)
    attempted, delivered = _rate(orders)
    # 30 derniers jours : commandes dont une tentative de livraison date de cette période.
    recent = orders.filter(delivery_attempts__created_at__gte=now - timedelta(days=30)).distinct()
    recent_attempted, recent_delivered = _rate(recent)
    access = catalog_access_for(seller, now)
    previous = (local.replace(day=1) - timedelta(days=1)).date()
    count, sales, commission = _month_totals(orders, local.year, local.month)
    last_count, last_sales, last_commission = _month_totals(orders, previous.year, previous.month)
    days_left = None
    if access.ends_at is not None:
        days_left = max(0, math.ceil((access.ends_at - now).total_seconds() / 86_400))
    return {
        "orders_this_month": orders.filter(
            created_at__year=local.year, created_at__month=local.month
        ).count(),
        "orders_attempted": attempted,
        "orders_delivered": delivered,
        "delivery_success_percent": _percent(delivered, attempted),
        "last_30_days_attempted": recent_attempted,
        "last_30_days_delivered": recent_delivered,
        "last_30_days_success_percent": _percent(recent_delivered, recent_attempted),
        "subscription_days_left": days_left,
        "sales_this_month_xof": sales,
        "commission_this_month_xof": commission,
        "orders_trend_percent": _trend(count, last_count),
        "sales_trend_percent": _trend(sales, last_sales),
        "commission_trend_percent": _trend(commission, last_commission),
    }


class SellerIndicatorsView(APIView):
    permission_classes = [IsSeller]

    @extend_schema(responses=SellerIndicatorsSerializer)
    def get(self, request):
        data = seller_indicators(request.user.seller_profile)
        return Response(SellerIndicatorsSerializer(data).data)
