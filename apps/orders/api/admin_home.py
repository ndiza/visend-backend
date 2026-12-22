"""Accueil admin (SC-30) et réglage des numéros de réception (DEC-96)."""

from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile, SuspensionAppeal
from apps.audit.services import record
from apps.catalog.models import CatalogSettings, Product
from apps.commissions.models import Commission
from apps.core.exceptions import error_response
from apps.core.periods import TIMELINE_SCALES
from apps.core.permissions import IsAdminRole, IsTeam, is_staff_member
from apps.logistics.models import ReceivingAccounts
from apps.logistics.selectors import refusal_stats_for
from apps.orders.api.admin_views import CASH_REMITTANCE_DELAY
from apps.orders.api.serializers import label_for
from apps.orders.finance import month_finance
from apps.orders.models import Dispute, Order, OrderStatusEvent
from apps.orders.stats import admin_timeline, admin_top
from apps.subscriptions.models import Subscription
from apps.subscriptions.selectors import _PAID_STATUSES as PAID_STATUSES
from apps.subscriptions.selectors import catalog_access_for, last_paid_subscription

S = Order.Status


class _PendingAppeal(serializers.Serializer):
    seller_id = serializers.UUIDField()
    full_name = serializers.CharField()
    created_at = serializers.DateTimeField()
    respond_by = serializers.DateTimeField()
    overdue = serializers.BooleanField()


_Counts = inline_serializer(
    name="AdminWorkQueues",
    fields={
        **{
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
                "commissions_due_xof",
                "awaiting_seller_overdue",
                "disputes_open",
            )
        },
        # DEC-163 (lot L4, A-10) : présent seulement pour l'admin, absent pour l'employé.
        "pending_appeals": _PendingAppeal(many=True, required=False),
    },
)


def _pending_appeals() -> list[dict]:
    now = timezone.now()
    appeals = (
        SuspensionAppeal.objects.filter(status=SuspensionAppeal.Status.PENDING)
        .select_related("seller")
        .order_by("respond_by")
    )
    return [
        {
            "seller_id": appeal.seller.public_id,
            "full_name": appeal.seller.full_name,
            "created_at": appeal.created_at,
            "respond_by": appeal.respond_by,
            "overdue": now > appeal.respond_by,
        }
        for appeal in appeals
    ]


AWAITING_SELLER_ALERT = timedelta(hours=24)  # DEC-100 : l'admin relance le vendeur
EXPIRING_WITHIN = timedelta(days=3)  # DEC-103


class _Row(serializers.Serializer):
    status = serializers.CharField()
    label = serializers.CharField()
    count = serializers.IntegerField()


class _Waiting(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    customer_name = serializers.CharField()
    seller = serializers.CharField()
    seller_id = serializers.UUIDField()
    since = serializers.DateTimeField()


class _Stock(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    stock_available = serializers.IntegerField()


class _Refusal(serializers.Serializer):
    seller_id = serializers.UUIDField()
    full_name = serializers.CharField()
    orders_attempted = serializers.IntegerField()
    orders_refused = serializers.IntegerField()
    refusal_rate_percent = serializers.IntegerField()


class _Expiring(serializers.Serializer):
    seller_id = serializers.UUIDField()
    full_name = serializers.CharField()
    level = serializers.IntegerField()
    ends_at = serializers.DateTimeField()


class _Month(serializers.Serializer):
    """DEC-105 : trois montants séparés, sans total. DEC-106 : marge ou prix manquants."""

    sales_xof = serializers.IntegerField()
    subscriptions_xof = serializers.IntegerField()
    transport_xof = serializers.IntegerField()
    margin_xof = serializers.IntegerField(allow_null=True)
    return_costs_xof = serializers.IntegerField()
    deductions_recovered_xof = serializers.IntegerField()
    missing_purchase_price = serializers.ListField(child=serializers.CharField())


class _Mix(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()
    count = serializers.IntegerField()


class AdminIndicatorsSerializer(serializers.Serializer):
    """DEC-103 à DEC-107."""

    today_by_status = _Row(many=True)
    awaiting_seller = _Waiting(many=True)
    low_stock_threshold = serializers.IntegerField()
    products_total = serializers.IntegerField(help_text="Produits du catalogue (hors archivés)")
    products_published = serializers.IntegerField()
    low_stock = _Stock(many=True)
    month = _Month()
    refusal_rates = _Refusal(many=True)
    subscriptions_expiring = _Expiring(many=True)
    seller_mix = _Mix(many=True)


def seller_mix() -> list[dict]:
    """Répartition des vendeurs actifs ou suspendus : essai, niveau en cours, expiré, aucun."""
    counts: dict[str, int] = {}
    for seller in SellerProfile.objects.filter(
        status__in=[SellerProfile.Status.APPROVED, SellerProfile.Status.SUSPENDED]
    ):
        access = catalog_access_for(seller)
        state = access.subscription_state
        key = f"level_{access.level}" if state in ("active", "grace") else state
        counts[key] = counts.get(key, 0) + 1
    order = ["trial", "level_1", "level_2", "level_3", "level_4", "expired", "none"]
    labels = {
        "trial": "Essai gratuit",
        "expired": "Expiré",
        "none": "Sans abonnement",
        **{f"level_{n}": f"Niveau {n}" for n in range(1, 5)},
    }
    return [{"key": k, "label": labels[k], "count": counts[k]} for k in order if counts.get(k)]


def _awaiting_seller_since() -> dict:
    """Commandes en attente d'un choix du vendeur, avec la date depuis laquelle (DEC-100).

    Isolée de `admin_indicators()` (P-06) : l'accueil admin n'a besoin que du compte, pas de
    tout le reste (taux de refus par vendeur, abonnements qui expirent...).
    """
    waiting = Order.objects.filter(status=S.AWAITING_SELLER).select_related("seller")
    since = dict(
        OrderStatusEvent.objects.filter(to_status=S.AWAITING_SELLER, order__in=waiting)
        .values("order_id")
        .annotate(at=Max("created_at"))
        .values_list("order_id", "at")
    )
    return {"waiting": waiting, "since": since}


def _awaiting_seller_overdue_count() -> int:
    now = timezone.now()
    awaiting = _awaiting_seller_since()
    since = awaiting["since"]
    return sum(1 for order_id, at in since.items() if now - at > AWAITING_SELLER_ALERT)


def admin_indicators() -> dict:
    now = timezone.now()
    today = (
        Order.objects.filter(created_at__date=timezone.localdate())
        .values("status", "is_dakar")
        .annotate(n=Count("id"))
    )
    by_label: dict[tuple[str, str], int] = {}
    for row in today:
        key = (row["status"], label_for(row["status"], row["is_dakar"]))
        by_label[key] = by_label.get(key, 0) + row["n"]
    order_of = {value: i for i, (value, _) in enumerate(S.choices)}

    awaiting = _awaiting_seller_since()
    waiting, since = awaiting["waiting"], awaiting["since"]
    overdue = [
        {
            "id": o.public_id,
            "code": o.code,
            "customer_name": o.customer_name,
            "seller": o.seller.full_name,
            "seller_id": o.seller.public_id,
            "since": since[o.pk],
        }
        for o in waiting
        if o.pk in since and now - since[o.pk] > AWAITING_SELLER_ALERT
    ]

    sellers = SellerProfile.objects.filter(orders__delivery_attempts__isnull=False).distinct()
    refusals = [
        {"seller_id": s.public_id, "full_name": s.full_name, **refusal_stats_for(s)}
        for s in sellers
    ]
    refusals.sort(key=lambda r: (-r["refusal_rate_percent"], r["full_name"]))

    # Dernière période payée de chaque vendeur : expire bientôt, sans prolongation déjà payée.
    candidates = (
        Subscription.objects.filter(ends_at__gte=now, ends_at__lte=now + EXPIRING_WITHIN)
        .select_related("seller", "plan")
        .order_by("ends_at")
    )
    latest = [
        sub
        for sub in candidates
        if (last := last_paid_subscription(sub.seller, now)) is not None
        and last.pk == sub.pk
        # une prolongation déjà payée (qui commence à la fin) retire le vendeur de la liste
        and not sub.seller.subscriptions.filter(
            status__in=PAID_STATUSES, ends_at__gt=sub.ends_at
        ).exists()
    ]
    expiring = [
        {
            "seller_id": sub.seller.public_id,
            "full_name": sub.seller.full_name,
            "level": sub.plan.level,
            "ends_at": sub.ends_at,
        }
        for sub in latest
    ]

    threshold = CatalogSettings.current().low_stock_threshold
    return {
        "today_by_status": [
            {"status": status, "label": label, "count": n}
            for (status, label), n in sorted(by_label.items(), key=lambda kv: order_of[kv[0][0]])
        ],
        "awaiting_seller": overdue,
        "low_stock_threshold": threshold,
        "products_total": Product.objects.exclude(status=Product.Status.ARCHIVED).count(),
        "products_published": Product.objects.filter(status=Product.Status.PUBLISHED).count(),
        # DEC-107 : stock bas = au plus le seuil réglé par l'admin.
        "low_stock": [
            {"id": p.public_id, "name": p.name, "stock_available": p.stock_available}
            for p in Product.objects.filter(
                status=Product.Status.PUBLISHED, stock_available__lte=threshold
            ).order_by("stock_available", "name")
        ],
        "month": vars(month_finance(now)),
        "refusal_rates": refusals,
        "subscriptions_expiring": expiring,
        "seller_mix": seller_mix(),
    }


STAFF_HIDDEN_QUEUES = (
    "sellers_to_review",
    "cash_to_confirm",
    "cash_overdue",
    "payments_pending",
    "commissions_due",
    "commissions_due_xof",
)


class AdminDashboardView(APIView):
    """Files de travail du jour, chacune avec son compteur (SC-30)."""

    permission_classes = [IsTeam]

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
        counts = Response(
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
                "commissions_due_xof": sum(
                    c.net_xof for c in Commission.objects.filter(status=Commission.Status.DUE)
                ),
                "awaiting_seller_overdue": _awaiting_seller_overdue_count(),
                "disputes_open": Dispute.objects.filter(status=Dispute.Status.OPEN).count(),
            }
        )
        if is_staff_member(request.user):
            # DEC-156 : ni montant ni tâche réservée à l'admin (argent, validation des vendeurs).
            for key in STAFF_HIDDEN_QUEUES:
                counts.data.pop(key, None)
        else:
            # DEC-163 (A-10) : les contestations ne sont visibles que par l'admin.
            counts.data["pending_appeals"] = _pending_appeals()
        return counts


class AdminIndicatorsView(APIView):
    """Indicateurs de l'accueil admin (DEC-103) et relances produit manquant (DEC-100)."""

    permission_classes = [IsAdminRole]

    @extend_schema(responses=AdminIndicatorsSerializer)
    def get(self, request):
        return Response(AdminIndicatorsSerializer(admin_indicators()).data)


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


class AdminStatsTimelineView(APIView):
    """Accueil admin : commandes et ventes de produits payées par période (graphique)."""

    permission_classes = [IsAdminRole]

    @extend_schema(
        parameters=[OpenApiParameter("scale", str, enum=list(TIMELINE_SCALES), required=False)],
        responses=inline_serializer(
            name="AdminStatsTimeline",
            fields={
                "scale": serializers.CharField(),
                "points": inline_serializer(
                    name="AdminStatsTimelinePoint",
                    many=True,
                    fields={
                        "start": serializers.DateField(),
                        "orders": serializers.IntegerField(),
                        "paid_orders": serializers.IntegerField(),
                        "sales_xof": serializers.IntegerField(),
                    },
                ),
            },
        ),
    )
    def get(self, request):
        scale = request.query_params.get("scale", "month")
        if scale not in TIMELINE_SCALES:
            return error_response(
                request,
                status.HTTP_400_BAD_REQUEST,
                "invalid_scale",
                "Échelle inconnue : day, week, month ou year.",
                {"scale": scale},
            )
        return Response({"scale": scale, "points": admin_timeline(scale)})


class AdminStatsTopView(APIView):
    """Accueil admin : produits les plus vendus et meilleurs vendeurs du mois."""

    permission_classes = [IsAdminRole]

    @extend_schema(
        responses=inline_serializer(
            name="AdminStatsTop",
            fields={
                "products": inline_serializer(
                    name="AdminTopProduct",
                    many=True,
                    fields={
                        "id": serializers.UUIDField(),
                        "name": serializers.CharField(),
                        "units": serializers.IntegerField(),
                        "sales_xof": serializers.IntegerField(),
                    },
                ),
                "sellers": inline_serializer(
                    name="AdminTopSeller",
                    many=True,
                    fields={
                        "id": serializers.UUIDField(),
                        "name": serializers.CharField(),
                        "orders": serializers.IntegerField(),
                        "sales_xof": serializers.IntegerField(),
                        "commissions_xof": serializers.IntegerField(),
                    },
                ),
                "categories": inline_serializer(
                    name="AdminTopCategory",
                    many=True,
                    fields={
                        "name": serializers.CharField(),
                        "sales_xof": serializers.IntegerField(),
                    },
                ),
            },
        )
    )
    def get(self, request):
        return Response(admin_top())
