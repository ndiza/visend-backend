"""Commissions et versements : côté admin (SC-38) et côté vendeur (SC-17)."""

from datetime import datetime, timedelta

from django.db.models import Count, Min, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek, TruncYear
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.commissions.models import Commission, Payout
from apps.commissions.services import (
    CommissionError,
    create_payout,
    mark_payout_failed,
    mark_payout_succeeded,
    outstanding_charges_xof,
)
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole, IsSeller


def _error(request, exc: CommissionError):
    return error_response(request, status.HTTP_409_CONFLICT, exc.code, exc.message, exc.details)


class CommissionSerializer(serializers.ModelSerializer):
    order_id = serializers.UUIDField(source="order.public_id", read_only=True)
    seller = serializers.SerializerMethodField()
    net_xof = serializers.IntegerField(read_only=True)
    payout_id = serializers.UUIDField(
        source="payout.idempotency_key", read_only=True, allow_null=True
    )

    class Meta:
        model = Commission
        fields = [
            "id",
            "order_id",
            "seller",
            "amount_xof",
            "deducted_xof",
            "net_xof",
            "due_at",
            "status",
            "payout_id",
            "order",
            "lines",
        ]

    order = serializers.SerializerMethodField()
    lines = serializers.SerializerMethodField()

    def get_seller(self, c) -> dict:
        """Compte de destination et titulaire (SC-38) ; gelé si le vendeur est suspendu (DEC-80)."""
        s = c.seller
        return {
            "id": str(s.public_id),
            "full_name": s.full_name,
            "frozen": s.status == SellerProfile.Status.SUSPENDED,
            "paid_today": self._paid_today(s.pk),
            "payout": {
                "wallet": s.payout_wallet,
                "phone": s.payout_phone,
                "account_name": s.payout_account_name,
            },
        }

    def _paid_today(self, seller_pk: int) -> bool:
        """DEC-101 : un versement non échoué existe déjà aujourd'hui pour ce vendeur."""
        cache = self.__dict__.setdefault("_paid_today_cache", {})
        if seller_pk not in cache:
            cache[seller_pk] = (
                Payout.objects.filter(seller_id=seller_pk, created_at__date=timezone.localdate())
                .exclude(status=Payout.Status.FAILED)
                .exists()
            )
        return cache[seller_pk]

    def get_order(self, c) -> dict:
        return {
            "customer_name": c.order.customer_name,
            "city": c.order.delivery_city.name,
            "created_at": c.order.created_at,
        }

    def get_lines(self, c) -> list[dict]:
        """Commission par exemplaire gardé (DEC-45)."""
        return [
            {
                "product_name": i.product.name,
                "quantity_kept": i.quantity_kept or 0,
                "unit_commission_xof": i.unit_commission_xof,
                "commission_xof": i.unit_commission_xof * (i.quantity_kept or 0),
            }
            for i in c.order.items.all()
            if i.quantity_kept
        ]


class PayoutSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="idempotency_key", read_only=True)
    seller = serializers.SerializerMethodField()
    commissions_count = serializers.IntegerField(source="commissions.count", read_only=True)

    class Meta:
        model = Payout
        fields = [
            "id",
            "amount_xof",
            "provider",
            "provider_reference",
            "payout_wallet",
            "payout_phone",
            "status",
            "created_at",
            "completed_at",
            "seller",
            "commissions_count",
        ]

    def get_seller(self, p) -> dict:
        return {
            "id": str(p.seller.public_id),
            "full_name": p.seller.full_name,
            "account_name": p.seller.payout_account_name,
        }


# --- Admin


@extend_schema(parameters=[OpenApiParameter("status", str, description="due, approved, paid")])
class AdminCommissionViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Commissions triées par échéance (DEC-63) : les plus urgentes en tête."""

    permission_classes = [IsAdminRole]
    serializer_class = CommissionSerializer

    def get_queryset(self):
        queryset = (
            Commission.objects.select_related("order__delivery_city", "seller", "payout")
            .prefetch_related("order__items__product")
            .order_by("due_at", "id")
        )
        wanted = self.request.query_params.get("status")
        return queryset.filter(status=wanted) if wanted else queryset


class PayoutCreateSerializer(serializers.Serializer):
    commission_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)


class PayoutReferenceSerializer(serializers.Serializer):
    provider_reference = serializers.CharField(max_length=128)


class AdminPayoutViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """DEC-62 : versement validé par l'admin, un par un ou par lot. Virement manuel (PD-08)."""

    permission_classes = [IsAdminRole]
    serializer_class = PayoutSerializer
    lookup_field = "idempotency_key"
    lookup_value_converter = "uuid"

    def get_queryset(self):
        queryset = Payout.objects.select_related("seller").order_by("-created_at", "-id")
        wanted = self.request.query_params.get("status")
        return queryset.filter(status=wanted) if wanted else queryset

    @extend_schema(request=PayoutCreateSerializer, responses={201: PayoutSerializer})
    def create(self, request):
        payload = PayoutCreateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        commissions = list(
            Commission.objects.filter(pk__in=payload.validated_data["commission_ids"])
        )
        try:
            payout = create_payout(commissions, admin=request.user)
        except CommissionError as exc:
            return _error(request, exc)
        record(request.user, "payout.approved", payout, after={"amount_xof": payout.amount_xof})
        return Response(PayoutSerializer(payout).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=PayoutReferenceSerializer, responses=PayoutSerializer)
    @action(detail=True, methods=["post"])
    def succeeded(self, request, idempotency_key=None):
        payload = PayoutReferenceSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            payout = mark_payout_succeeded(
                self.get_object(),
                admin=request.user,
                provider_reference=payload.validated_data["provider_reference"],
            )
        except CommissionError as exc:
            return _error(request, exc)
        record(
            request.user,
            "payout.succeeded",
            payout,
            after={"amount_xof": payout.amount_xof, "reference": payout.provider_reference},
        )
        return Response(PayoutSerializer(payout).data)

    @extend_schema(request=None, responses=PayoutSerializer)
    @action(detail=True, methods=["post"])
    def failed(self, request, idempotency_key=None):
        try:
            payout = mark_payout_failed(self.get_object(), admin=request.user)
        except CommissionError as exc:
            return _error(request, exc)
        record(request.user, "payout.failed", payout)
        return Response(PayoutSerializer(payout).data)


# --- Vendeur


class SellerCommissionViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsSeller]
    serializer_class = CommissionSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Commission.objects.none()
        return (
            Commission.objects.filter(seller=self.request.user.seller_profile)
            .select_related("order__delivery_city", "seller", "payout")
            .prefetch_related("order__items__product")
            .order_by("-created_at", "-id")
        )


class SellerCommissionSummaryView(APIView):
    """SC-17 : dues, versées, prochain versement, montant restant dû (DEC-85)."""

    permission_classes = [IsSeller]

    @extend_schema(
        responses=inline_serializer(
            name="CommissionSummary",
            fields={
                "due_xof": serializers.IntegerField(),
                "paid_xof": serializers.IntegerField(),
                "next_due_at": serializers.DateTimeField(allow_null=True),
                "outstanding_charges_xof": serializers.IntegerField(),
            },
        )
    )
    def get(self, request):
        seller = request.user.seller_profile
        mine = Commission.objects.filter(seller=seller)
        pending = mine.exclude(status=Commission.Status.PAID)
        due = sum(c.net_xof for c in pending)
        paid = mine.filter(status=Commission.Status.PAID).aggregate(
            total=Sum("amount_xof"), deducted=Sum("deducted_xof")
        )
        return Response(
            {
                "due_xof": due,
                "paid_xof": (paid["total"] or 0) - (paid["deducted"] or 0),
                "next_due_at": pending.aggregate(nxt=Min("due_at"))["nxt"],
                "outstanding_charges_xof": outstanding_charges_xof(seller),
            }
        )


# Graphique de l'accueil vendeur : nombre de périodes affichées pour chaque échelle.
TIMELINE_SCALES = {
    "day": (TruncDay, 30),
    "week": (TruncWeek, 12),
    "month": (TruncMonth, 12),
    "year": (TruncYear, 5),
}


def _period_starts(scale: str, count: int, now: datetime) -> list[datetime]:
    """Débuts des `count` dernières périodes, de la plus ancienne à la courante (UTC = Dakar)."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if scale == "day":
        return [day - timedelta(days=i) for i in range(count - 1, -1, -1)]
    if scale == "week":
        monday = day - timedelta(days=day.weekday())
        return [monday - timedelta(weeks=i) for i in range(count - 1, -1, -1)]
    if scale == "month":
        starts, cursor = [], day.replace(day=1)
        for _ in range(count):
            starts.append(cursor)
            cursor = (cursor - timedelta(days=1)).replace(day=1)
        return starts[::-1]
    year = day.replace(month=1, day=1)
    return [year.replace(year=year.year - i) for i in range(count - 1, -1, -1)]


class SellerCommissionTimelineView(APIView):
    """Accueil vendeur : commissions gagnées par jour, semaine, mois ou année.

    Une commission est « gagnée » à sa création, c'est-à-dire quand la commande est payée
    (DEC-32). Montant brut (avant retenue DEC-85, affichée à part sur l'écran Commissions).
    Lecture seule : aucune donnée n'est modifiée.
    """

    permission_classes = [IsSeller]

    @extend_schema(
        parameters=[
            OpenApiParameter("scale", str, enum=list(TIMELINE_SCALES), required=False),
        ],
        responses=inline_serializer(
            name="CommissionTimeline",
            fields={
                "scale": serializers.CharField(),
                "points": inline_serializer(
                    name="CommissionTimelinePoint",
                    many=True,
                    fields={
                        "start": serializers.DateField(),
                        "amount_xof": serializers.IntegerField(),
                        "orders": serializers.IntegerField(),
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
        trunc, count = TIMELINE_SCALES[scale]
        starts = _period_starts(scale, count, timezone.now())
        rows = (
            Commission.objects.filter(seller=request.user.seller_profile, created_at__gte=starts[0])
            .annotate(period=trunc("created_at"))
            .values("period")
            .annotate(amount=Sum("amount_xof"), orders=Count("id"))
        )
        by_period = {row["period"].date(): row for row in rows}
        points = []
        for start in starts:
            row = by_period.get(start.date())
            points.append(
                {
                    "start": start.date().isoformat(),
                    "amount_xof": row["amount"] if row else 0,
                    "orders": row["orders"] if row else 0,
                }
            )
        return Response({"scale": scale, "points": points})


class SellerPayoutViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """SC-17 : historique des versements du vendeur (date, montant, compte)."""

    permission_classes = [IsSeller]
    serializer_class = PayoutSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Payout.objects.none()
        return (
            Payout.objects.filter(seller=self.request.user.seller_profile)
            .select_related("seller")
            .order_by("-created_at", "-id")
        )
