"""File des commandes côté admin (F-ORD-04, SC-34, DEC-26, DEC-52, DEC-64, DEC-65).

Ici : confirmer, préparer, expédier (choix du livreur ou du transporteur), annuler. La livraison,
l'encaissement et les paiements passent par les écrans de livraison (étape A4b).
"""

import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Prefetch, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.models import SellerProfile
from apps.audit.api import JournalEntrySerializer
from apps.audit.selectors import journal_for
from apps.audit.services import record
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole, IsTeam
from apps.logistics.models import DeliveryAttempt, MobilePayment
from apps.logistics.services import (
    confirm_cash_remittance,
    confirm_mobile_payment,
    confirm_refused_return,
    delivery_quote,
    record_customer_return,
    record_delivery,
)
from apps.orders.api.serializers import SellerOrderDetailSerializer, label_for
from apps.orders.api.views import _order_error
from apps.orders.models import Order, OrderStatusEvent, strip_order_code_prefix
from apps.orders.services import (
    ALLOWED_TRANSITIONS,
    OrderError,
    cancel_order_by_admin,
    mark_missing_items,
    transition,
)

S = Order.Status
CASH_REMITTANCE_DELAY = timedelta(hours=24)  # DEC-47 : remise sous 24 h après l'encaissement
ADMIN_STEPS = {S.CONFIRMED, S.PREPARING, S.SHIPPING, S.CANCELLED, S.RETURNED}


def _money_and_stock_details(action_name: str, order) -> dict:
    """DEC-97 : montant, référence et quantités de chaque action sur l'argent ou le stock."""
    order.refresh_from_db()
    items = list(order.items.select_related("product"))
    if action_name == "order.delivery_recorded":
        last = order.delivery_attempts.order_by("-created_at").first()
        details = {"outcome": last.outcome if last else ""}
        if all(i.quantity_kept is not None for i in items):
            details["kept"] = {i.product.name: i.quantity_kept for i in items}
        remittance = getattr(order, "cash_remittance", None)
        if remittance is not None:
            details["amount_collected_xof"] = remittance.amount_collected_xof
        return details
    if action_name == "order.cash_remitted":
        return {"amount_xof": order.cash_remittance.amount_collected_xof}
    if action_name == "order.mobile_payment_confirmed":
        payment = order.mobile_payments.order_by("-created_at").first()
        return {
            "amount_xof": payment.amount_xof,
            "provider": payment.provider,
            "reference": payment.provider_reference,
        }
    if action_name == "order.refused_returned":
        return {
            "returned": {
                i.product.name: i.effective_quantity - i.quantity_kept
                for i in items
                if i.quantity_kept is not None and i.effective_quantity > i.quantity_kept
            }
        }
    return {}


class AdminOrderSerializer(SellerOrderDetailSerializer):
    seller = serializers.SerializerMethodField()
    carrier = serializers.SerializerMethodField()

    refused_return_pending = serializers.BooleanField(read_only=True)
    cash = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    next_steps = serializers.SerializerMethodField()

    class Meta(SellerOrderDetailSerializer.Meta):
        fields = [
            *SellerOrderDetailSerializer.Meta.fields,
            "seller",
            "carrier",
            "refused_return_pending",
            "refused_returned_at",
            "cash",
            "payments",
            "next_steps",
            "can_mark_missing",
        ]

    can_mark_missing = serializers.SerializerMethodField()

    def get_can_mark_missing(self, order) -> bool:
        """DEC-99 : un manquant se signale avant l'expédition."""
        return order.status in (S.CONFIRMED, S.PREPARING)

    def get_seller(self, order) -> dict:
        return {"id": str(order.seller.public_id), "full_name": order.seller.full_name}

    def get_carrier(self, order) -> dict:
        return {"kind": order.carrier_kind, "name": order.carrier_name}

    def get_cash(self, order) -> dict | None:
        """Dans Dakar : espèces encaissées et remise (DEC-46). En retard après 24 h (DEC-47)."""
        remittance = getattr(order, "cash_remittance", None)
        if remittance is None:
            return None
        overdue = (
            remittance.remitted_at is None
            and timezone.now() - remittance.collected_at > CASH_REMITTANCE_DELAY
        )
        return {
            "amount_xof": remittance.amount_collected_xof,
            "collected_at": remittance.collected_at,
            "remitted_at": remittance.remitted_at,
            "overdue": overdue,
        }

    def get_next_steps(self, order) -> list[str]:
        """Étapes que l'admin peut déclencher depuis l'étape actuelle (règles du serveur)."""
        if order.status == S.AWAITING_SELLER:
            return []  # DEC-99 : seul le vendeur choisit la suite
        return sorted(ALLOWED_TRANSITIONS[order.status] & ADMIN_STEPS)

    def get_payments(self, order) -> list[dict]:
        # P-06 : `.all()` (jamais `.order_by()`) pour rester sur la relation prefetchée
        # (déjà triée par `Prefetch` dans `get_queryset`), sinon une requête part par ligne.
        return [
            {
                "amount_xof": p.amount_xof,
                "provider": p.provider,
                "reference": p.provider_reference,
                "confirmed_at": p.confirmed_at,
            }
            for p in order.mobile_payments.all()
        ]


class KeptLineSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=0)


class DeliverySerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(DeliveryAttempt.Outcome.choices)
    kept = KeptLineSerializer(many=True, required=False)
    amount_collected_xof = serializers.IntegerField(min_value=0, required=False)
    note = serializers.CharField(max_length=255, required=False, allow_blank=True)


class MobilePaymentSerializer(serializers.Serializer):
    # Mêmes choix que SellerProfile.PayoutWallet (B9 : même nom de composant OpenAPI qu'un
    # seul portefeuille, pas deux enums différents pour les mêmes valeurs).
    wallet = serializers.ChoiceField(SellerProfile.PayoutWallet.choices)
    provider_reference = serializers.CharField(max_length=128)
    amount_xof = serializers.IntegerField(min_value=1)


class BulkNextStepSerializer(serializers.Serializer):
    """DEC-183 : plusieurs commandes à faire passer à l'étape suivante."""

    order_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=200)
    carrier_kind = serializers.ChoiceField(Order.CarrierKind.choices, required=False)
    carrier_name = serializers.CharField(max_length=120, required=False, allow_blank=True)


class QuickSettleSerializer(serializers.Serializer):
    """DEC-183 : « Livrée et payée ». Hors de Dakar, moyen et référence du paiement reçu."""

    wallet = serializers.ChoiceField(
        SellerProfile.PayoutWallet.choices, required=False, allow_blank=True, default=""
    )
    provider_reference = serializers.CharField(
        max_length=128, required=False, allow_blank=True, default=""
    )


class MissingItemsSerializer(serializers.Serializer):
    missing = KeptLineSerializer(many=True, allow_empty=False)


class TransitionSerializer(serializers.Serializer):
    to_status = serializers.ChoiceField(sorted(ADMIN_STEPS))
    carrier_kind = serializers.ChoiceField(Order.CarrierKind.choices, required=False)
    carrier_name = serializers.CharField(max_length=150, required=False, allow_blank=True)


class _ReturnedItem(serializers.Serializer):
    product_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)


class CustomerReturnSerializer(serializers.Serializer):
    items = _ReturnedItem(many=True, allow_empty=False)


@extend_schema(
    parameters=[
        OpenApiParameter("status", str, description="Filtrer par étape"),
        OpenApiParameter("zone", str, enum=["dakar", "outside"], description="Dakar ou hors Dakar"),
        OpenApiParameter("seller", str, description="Identifiant public du vendeur"),
        OpenApiParameter("carrier", str, description="Nom du livreur ou du transporteur"),
        OpenApiParameter("search", str, description="Client (nom, bout de téléphone) ou vendeur"),
        OpenApiParameter(
            "refused_return_pending",
            str,
            enum=["true"],
            description="Produits refusés (livraison partielle) attendus au dépôt",
        ),
    ]
)
class AdminOrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    # DEC-156 : l'employé traite les commandes et saisit les livraisons. Ce qui confirme de
    # l'argent reçu (espèces, paiement hors Dakar) ou en rend (retour client) reste à l'admin.
    permission_classes = [IsTeam]
    ADMIN_ONLY_ACTIONS = ("cash_remittance", "mobile_payment", "customer_return")

    def get_permissions(self):
        if self.action in self.ADMIN_ONLY_ACTIONS:
            return [IsAdminRole()]
        return super().get_permissions()

    serializer_class = AdminOrderSerializer
    lookup_field = "public_id"
    lookup_value_converter = "uuid"

    def get_queryset(self):
        # P-06 (relecture, 22/12) : évite une requête par commande pour l'historique, la
        # commission et les paiements (67 requêtes pour 20 lignes). `Prefetch` avec l'ordre
        # déjà posé ici : le sérialiseur doit lire `.all()`, jamais `.order_by(...)` sur ces
        # relations, sinon Django relance une requête et ignore le cache de prefetch.
        queryset = (
            Order.objects.select_related("seller", "delivery_city", "cash_remittance", "commission")
            .prefetch_related(
                "items__product",
                Prefetch(
                    "status_events", queryset=OrderStatusEvent.objects.order_by("created_at", "id")
                ),
                Prefetch("mobile_payments", queryset=MobilePayment.objects.order_by("created_at")),
            )
            .order_by("created_at", "id")  # file de travail : les plus anciennes d'abord
        )
        params = self.request.query_params
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("zone") in ("dakar", "outside"):
            queryset = queryset.filter(is_dakar=params["zone"] == "dakar")
        if params.get("seller"):
            seller_id = _uuid_or_none(params["seller"])
            queryset = (
                queryset.filter(seller__public_id=seller_id) if seller_id else queryset.none()
            )
        if params.get("carrier"):
            queryset = queryset.filter(carrier_name=params["carrier"])
        search = params.get("search", "").strip()
        if search:
            digits = "".join(c for c in search if c.isdigit())
            match = Q(customer_name__icontains=search) | Q(seller__full_name__icontains=search)
            code = strip_order_code_prefix(search)
            if len(code) >= 4:  # code de commande (DEC-98), avec ou sans « AD- » / « VS- »
                match |= Q(code__icontains=code)
            if len(digits) >= 4:
                match |= Q(customer_phone__contains=digits)
            queryset = queryset.filter(match)
        if params.get("refused_return_pending") == "true":
            # DEC-91 : produits refusés attendus au dépôt.
            queryset = queryset.filter(
                refused_returned_at__isnull=True,
                items__quantity_kept__lt=F("items__quantity") - F("items__quantity_missing"),
            ).distinct()
        return queryset

    @extend_schema(request=TransitionSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"])
    def transitions(self, request, public_id=None):
        order = self.get_object()
        payload = TransitionSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        target = payload.validated_data["to_status"]
        before = {"status": order.status}
        kind = payload.validated_data.get("carrier_kind")
        if S.AWAITING_SELLER in (target, order.status):
            # DEC-99 : on y entre en signalant les manquants ; seul le vendeur en fait sortir.
            return error_response(
                request,
                400,
                "seller_choice_pending",
                "Le vendeur doit choisir : envoyer le reste ou annuler la commande.",
            )
        if target == S.SHIPPING and not kind:
            return error_response(
                request,
                400,
                "carrier_required",
                "Choisissez le livreur Access Digital Groupe ou un transporteur extérieur.",
            )
        try:
            # Une seule transaction : si l'étape est refusée, le transporteur n'est pas enregistré.
            with transaction.atomic():
                if target == S.CANCELLED:
                    order = cancel_order_by_admin(order, admin=request.user)
                else:
                    if target == S.SHIPPING:
                        order.carrier_kind = kind
                        order.carrier_name = payload.validated_data.get("carrier_name", "")
                        order.save(update_fields=["carrier_kind", "carrier_name", "updated_at"])
                    order = transition(order, target, actor=request.user)
                record(
                    request.user,
                    "order.transition",
                    order,
                    before=before,
                    after={"status": order.status},
                )
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(AdminOrderSerializer(order).data)

    # --- Livraison et encaissement (étape A4b, SC-35, SC-36) ------------------------------

    def _act(self, request, func, action_name, **kwargs):
        order = self.get_object()
        before = {"status": order.status}
        try:
            with transaction.atomic():
                order = func(order, admin=request.user, **kwargs)
                after = {"status": order.status, **_money_and_stock_details(action_name, order)}
                record(request.user, action_name, order, before=before, after=after)
        except OrderError as exc:
            return _order_error(request, exc)
        order.refresh_from_db()
        return Response(AdminOrderSerializer(order).data)

    @extend_schema(request=DeliverySerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"])
    def delivery(self, request, public_id=None):
        payload = DeliverySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        return self._act(
            request,
            record_delivery,
            "order.delivery_recorded",
            outcome=data["outcome"],
            kept={k["product_id"]: k["quantity"] for k in data.get("kept", [])},
            amount_collected_xof=data.get("amount_collected_xof"),
            note=data.get("note", ""),
        )

    @extend_schema(request=None, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="cash-remittance")
    def cash_remittance(self, request, public_id=None):
        return self._act(request, confirm_cash_remittance, "order.cash_remitted")

    @extend_schema(
        request=inline_serializer("KeptInput", {"kept": KeptLineSerializer(many=True)}),
        responses=inline_serializer(
            "DeliveryQuote",
            {
                "products_xof": serializers.IntegerField(),
                "transport_xof": serializers.IntegerField(),
                "to_collect_xof": serializers.IntegerField(),
                "commission_xof": serializers.IntegerField(),
                "nothing_kept": serializers.BooleanField(),
            },
        ),
    )
    @action(detail=True, methods=["post"], url_path="delivery-quote")
    def delivery_quote(self, request, public_id=None):
        """Montant à encaisser selon les produits gardés, avant la saisie (ne modifie rien)."""
        payload = KeptLineSerializer(data=request.data.get("kept", []), many=True)
        payload.is_valid(raise_exception=True)
        try:
            quote = delivery_quote(
                self.get_object(), {k["product_id"]: k["quantity"] for k in payload.validated_data}
            )
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(quote)

    @extend_schema(responses=JournalEntrySerializer(many=True))
    @action(detail=True, methods=["get"])
    def journal(self, request, public_id=None):
        """Historique des actions, avec auteur, date, montants et quantités (DEC-97)."""
        order = self.get_object()
        entries = journal_for(order)
        for entry in entries:
            target = entry["after"].get("status")
            if entry["action"] == "order.transition" and target:
                # « Étape : Confirmée » plutôt que « Étape changée » (libellé selon la zone).
                entry["label"] = f"Étape : {label_for(target, order.is_dakar)}"
        return Response(JournalEntrySerializer(entries, many=True).data)

    @extend_schema(request=MissingItemsSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="missing-items")
    def missing_items(self, request, public_id=None):
        """DEC-99 : exemplaires introuvables avant l'expédition ; le vendeur choisit la suite."""
        order = self.get_object()
        payload = MissingItemsSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        missing: dict = {}
        for line in payload.validated_data["missing"]:
            if line["quantity"]:
                missing[line["product_id"]] = missing.get(line["product_id"], 0) + line["quantity"]
        try:
            order = mark_missing_items(order, admin=request.user, missing=missing)
        except OrderError as exc:
            return _order_error(request, exc)
        return Response(AdminOrderSerializer(order).data)

    @extend_schema(request=None, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="refused-return")
    def refused_return(self, request, public_id=None):
        """DEC-91 : les produits refusés lors d'une livraison partielle sont revenus au dépôt."""
        return self._act(request, confirm_refused_return, "order.refused_returned")

    @extend_schema(request=CustomerReturnSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="customer-return")
    def customer_return(self, request, public_id=None):
        """DEC-126 : produits rendus par le client après paiement, revenus au dépôt."""
        payload = CustomerReturnSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        return self._act(
            request,
            record_customer_return,
            "order.customer_returned",
            returned={str(i["product_id"]): i["quantity"] for i in payload.validated_data["items"]},
        )

    # --- Commandes rapides (DEC-183) : admin et employé -------------------------------------

    @extend_schema(
        request=inline_serializer(
            "BulkNextStepInput",
            {
                "order_ids": serializers.ListField(child=serializers.UUIDField(), max_length=200),
                "carrier_kind": serializers.ChoiceField(Order.CarrierKind.choices, required=False),
                "carrier_name": serializers.CharField(required=False, allow_blank=True),
            },
        ),
        responses=inline_serializer(
            "BulkNextStepResult",
            {
                "results": serializers.ListField(child=serializers.DictField()),
            },
        ),
    )
    @action(detail=False, methods=["post"], url_path="bulk-next-step")
    def bulk_next_step(self, request):
        from apps.orders.quick import advance_orders

        payload = BulkNextStepSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        results = advance_orders(
            data["order_ids"],
            actor=request.user,
            carrier_kind=data.get("carrier_kind", ""),
            carrier_name=data.get("carrier_name", ""),
        )
        return Response({"results": results})

    @extend_schema(request=QuickSettleSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="quick-settle")
    def quick_settle(self, request, public_id=None):
        from apps.orders.quick import quick_settle

        payload = QuickSettleSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        order = self.get_object()
        try:
            order = quick_settle(order, actor=request.user, **payload.validated_data)
        except OrderError as exc:
            return _order_error(request, exc)
        order.refresh_from_db()
        return Response(AdminOrderSerializer(order).data)

    @extend_schema(request=MobilePaymentSerializer, responses=AdminOrderSerializer)
    @action(detail=True, methods=["post"], url_path="mobile-payment")
    def mobile_payment(self, request, public_id=None):
        payload = MobilePaymentSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        return self._act(
            request,
            confirm_mobile_payment,
            "order.mobile_payment_confirmed",
            **payload.validated_data,
        )


def _uuid_or_none(value: str):
    """Un identifiant mal formé ne doit pas provoquer d'erreur 500 (P-02) : il ne trouve rien."""
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
