"""Accueil admin (SC-30) et réglage des numéros de réception (DEC-96)."""

from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.commissions.models import Commission
from apps.core.permissions import IsAdminRole
from apps.logistics.models import ReceivingAccounts
from apps.orders.api.admin_views import CASH_REMITTANCE_DELAY
from apps.orders.models import Order

S = Order.Status

_Counts = inline_serializer(
    name="AdminWorkQueues",
    fields={
        name: serializers.IntegerField()
        for name in (
            "sellers_to_review",
            "orders_to_confirm",
            "orders_to_prepare",
            "orders_to_ship",
            "orders_shipping",
            "cash_to_confirm",
            "cash_overdue",
            "payments_pending",
            "refused_returns_pending",
            "commissions_due",
        )
    },
)


class AdminDashboardView(APIView):
    """Files de travail du jour, chacune avec son compteur (SC-30)."""

    permission_classes = [IsAdminRole]

    @extend_schema(responses=_Counts)
    def get(self, request):
        orders = Order.objects
        cash_waiting = orders.filter(
            status=S.DELIVERED, is_dakar=True, cash_remittance__remitted_at__isnull=True
        )
        refused_pending = (
            orders.filter(refused_returned_at__isnull=True)
            .filter(
                items__quantity_kept__isnull=False,
                status__in=[S.DELIVERED, S.PAID, S.COMMISSION_PAID],
            )
            .distinct()
        )
        refused_pending = [
            o for o in refused_pending.prefetch_related("items") if o.refused_return_pending
        ]
        return Response(
            {
                "sellers_to_review": SellerProfile.objects.filter(
                    status=SellerProfile.Status.PENDING_REVIEW,
                    phone_verified_at__isnull=False,
                )
                .exclude(id_document="")
                .exclude(payout_phone="")
                .count(),
                "orders_to_confirm": orders.filter(status=S.NEW).count(),
                "orders_to_prepare": orders.filter(status=S.CONFIRMED).count(),
                "orders_to_ship": orders.filter(status=S.PREPARING).count(),
                "orders_shipping": orders.filter(status=S.SHIPPING).count(),
                "cash_to_confirm": cash_waiting.count(),
                "cash_overdue": cash_waiting.filter(
                    cash_remittance__collected_at__lt=timezone.now() - CASH_REMITTANCE_DELAY
                ).count(),
                "payments_pending": orders.filter(status=S.DELIVERED, is_dakar=False).count(),
                "refused_returns_pending": len(refused_pending),
                "commissions_due": Commission.objects.filter(status=Commission.Status.DUE).count(),
            }
        )


class ReceivingAccountsSerializer(serializers.Serializer):
    wave_number = serializers.CharField(max_length=30, allow_blank=True)
    orange_money_number = serializers.CharField(max_length=30, allow_blank=True)
    updated_at = serializers.DateTimeField(read_only=True)


class ReceivingAccountsView(APIView):
    """Numéros Wave / Orange Money de VISEND : réglage modifiable par l'admin (DEC-96)."""

    permission_classes = [IsAdminRole]

    @extend_schema(responses=ReceivingAccountsSerializer)
    def get(self, request):
        return Response(ReceivingAccountsSerializer(ReceivingAccounts.current()).data)

    @extend_schema(request=ReceivingAccountsSerializer, responses=ReceivingAccountsSerializer)
    def put(self, request):
        payload = ReceivingAccountsSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        with transaction.atomic():
            accounts = ReceivingAccounts.current()
            before = {"wave": accounts.wave_number, "orange_money": accounts.orange_money_number}
            accounts.wave_number = payload.validated_data["wave_number"].strip()
            accounts.orange_money_number = payload.validated_data["orange_money_number"].strip()
            accounts.updated_by = request.user
            accounts.save()
            record(
                request.user,
                "settings.receiving_accounts.updated",
                accounts,
                before=before,
                after={"wave": accounts.wave_number, "orange_money": accounts.orange_money_number},
            )
        return Response(ReceivingAccountsSerializer(accounts).data)
