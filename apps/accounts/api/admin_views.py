"""Gestion des vendeurs par l'admin (F-ADM-01, UP-04, DEC-75, DEC-80, DEC-85)."""

import mimetypes
from pathlib import PurePosixPath

from django.db.models import Q
from django.http import FileResponse, Http404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.appeals import answer_appeal
from apps.accounts.models import SellerProfile, SuspensionAppeal
from apps.accounts.selectors import payout_hold_until
from apps.accounts.services import (
    AccountError,
    approve_seller,
    reactivate_seller,
    reject_seller,
    suspend_seller,
)
from apps.audit.api import JournalEntrySerializer
from apps.audit.selectors import journal_for
from apps.audit.services import record
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole
from apps.logistics.selectors import refusal_stats_for
from apps.subscriptions.selectors import catalog_access_for


class AdminSellerSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    phone_verified = serializers.SerializerMethodField()
    documents_submitted = serializers.SerializerMethodField()
    # DEC-116 : connexion par e-mail, compte de versement ajouté plus tard dans « Compte ».
    email = serializers.EmailField(source="user.email", read_only=True)
    email_verified = serializers.SerializerMethodField()
    payout_set = serializers.SerializerMethodField()

    class Meta:
        model = SellerProfile
        fields = [
            "id",
            "full_name",
            "phone",
            "legal_status",
            "status",
            "review_note",
            "phone_verified",
            "documents_submitted",
            "email",
            "email_verified",
            "payout_set",
            "created_at",
        ]

    def get_phone_verified(self, seller) -> bool:
        return seller.phone_verified_at is not None

    def get_email_verified(self, seller) -> bool:
        return seller.email_verified_at is not None

    def get_payout_set(self, seller) -> bool:
        return bool(seller.payout_phone)

    def get_documents_submitted(self, seller) -> bool:
        return bool(seller.id_document) and bool(seller.payout_phone)


class AdminSellerDetailSerializer(AdminSellerSerializer):
    payout = serializers.SerializerMethodField()
    subscription = serializers.SerializerMethodField()
    refusals = serializers.SerializerMethodField()
    appeal = serializers.SerializerMethodField()

    class Meta(AdminSellerSerializer.Meta):
        fields = [
            *AdminSellerSerializer.Meta.fields,
            "ninea",
            "payout",
            "subscription",
            "refusals",
            "appeal",
        ]

    def get_payout(self, seller) -> dict:
        # DEC-75 : l'admin compare le titulaire du compte au nom de la CNI.
        # DEC-158 (conception §3.4) : date du dernier changement et fin du blocage de 72 h
        # (étiquette « compte modifié il y a moins de 72 h »).
        return {
            "wallet": seller.payout_wallet,
            "phone": seller.payout_phone,
            "account_name": seller.payout_account_name,
            "changed_at": seller.payout_changed_at,
            "hold_until": payout_hold_until(seller),
        }

    def get_subscription(self, seller) -> dict:
        access = catalog_access_for(seller)
        return {
            "level": access.level,
            "state": access.subscription_state,
            "ends_at": access.ends_at,
        }

    def get_refusals(self, seller) -> dict:
        return refusal_stats_for(seller)

    def get_appeal(self, seller) -> dict | None:
        # DEC-163 (lot L4, A-10) : réservé à l'admin — ce serializer n'est jamais exposé à
        # l'employé, le `viewset` entier est `IsAdminRole`.
        # Même règle que la vue vendeur (`SellerSuspensionAppealView.get`) : seule la
        # contestation de la suspension EN COURS compte (`suspended_at == reviewed_at`).
        # Un vendeur non suspendu, ou suspendu de nouveau sans avoir recontesté, ne doit
        # jamais montrer la contestation d'une suspension précédente (levée ou maintenue).
        appeal = (
            seller.suspension_appeals.filter(suspended_at=seller.reviewed_at)
            .order_by("-created_at")
            .first()
            if seller.reviewed_at is not None
            else None
        )
        if appeal is None:
            return None
        return {
            "id": str(appeal.public_id),
            "text": appeal.text,
            "status": appeal.status,
            "created_at": appeal.created_at,
            "respond_by": appeal.respond_by,
            "response": appeal.response,
            "responded_at": appeal.responded_at,
            "overdue": appeal.status == SuspensionAppeal.Status.PENDING
            and timezone.now() > appeal.respond_by,
        }


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)


class AppealResponseSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["lifted", "upheld"])
    response = serializers.CharField(max_length=1_000)


@extend_schema(
    parameters=[
        OpenApiParameter("status", str, description="Filtrer par statut"),
        OpenApiParameter("search", str, description="Nom ou bout de téléphone du vendeur"),
    ]
)
class AdminSellerViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsAdminRole]
    lookup_field = "public_id"
    lookup_value_converter = "uuid"

    def get_queryset(self):
        queryset = SellerProfile.objects.select_related("user").order_by("-created_at", "-id")
        wanted = self.request.query_params.get("status")
        if wanted:
            queryset = queryset.filter(status=wanted)
        search = self.request.query_params.get("search", "").strip()
        if search:
            digits = "".join(c for c in search if c.isdigit())
            match = Q(full_name__icontains=search) | Q(user__email__icontains=search)
            if len(digits) >= 4:
                match |= Q(phone__contains=digits)
            queryset = queryset.filter(match)
        return queryset

    def get_serializer_class(self):
        return AdminSellerDetailSerializer if self.action != "list" else AdminSellerSerializer

    def _run(self, request, func, *args):
        try:
            seller = func(self.get_object(), request.user, *args)
        except AccountError as exc:
            return error_response(request, 400, exc.code, exc.message, exc.details)
        return Response(AdminSellerDetailSerializer(seller).data)

    @extend_schema(request=None, responses=AdminSellerDetailSerializer)
    @action(detail=True, methods=["post"])
    def approve(self, request, public_id=None):
        return self._run(request, approve_seller)

    @extend_schema(request=ReasonSerializer, responses=AdminSellerDetailSerializer)
    @action(detail=True, methods=["post"])
    def reject(self, request, public_id=None):
        payload = ReasonSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        return self._run(request, reject_seller, payload.validated_data["reason"])

    @extend_schema(request=ReasonSerializer, responses=AdminSellerDetailSerializer)
    @action(detail=True, methods=["post"])
    def suspend(self, request, public_id=None):
        payload = ReasonSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        return self._run(request, suspend_seller, payload.validated_data["reason"])

    @extend_schema(request=None, responses=AdminSellerDetailSerializer)
    @action(detail=True, methods=["post"])
    def reactivate(self, request, public_id=None):
        return self._run(request, reactivate_seller)

    @extend_schema(request=AppealResponseSerializer, responses=AdminSellerDetailSerializer)
    @action(detail=True, methods=["post"], url_path="appeal-response")
    def appeal_response(self, request, public_id=None):
        """DEC-163 : réservé à l'admin (`IsAdminRole` du `viewset`), jamais l'employé."""
        seller = self.get_object()
        payload = AppealResponseSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        appeal = (
            seller.suspension_appeals.filter(status=SuspensionAppeal.Status.PENDING)
            .order_by("-created_at")
            .first()
        )
        if appeal is None:
            return error_response(
                request, 409, "no_pending_appeal", "Aucune contestation en attente."
            )
        try:
            answer_appeal(
                request.user,
                appeal,
                decision=payload.validated_data["decision"],
                response=payload.validated_data["response"],
            )
        except AccountError as exc:
            return error_response(request, 400, exc.code, exc.message, exc.details)
        seller.refresh_from_db()
        return Response(AdminSellerDetailSerializer(seller).data)

    @extend_schema(responses=JournalEntrySerializer(many=True))
    @action(detail=True, methods=["get"])
    def journal(self, request, public_id=None):
        """Historique des décisions sur ce vendeur et des consultations de sa CNI (DEC-97)."""
        return Response(JournalEntrySerializer(journal_for(self.get_object()), many=True).data)

    @extend_schema(responses={(200, "image/*"): bytes})
    @action(detail=True, methods=["get"], url_path="id-document")
    def id_document(self, request, public_id=None):
        """DEC-75 : CNI visible par l'admin seulement ; chaque consultation est journalisée."""
        seller = self.get_object()
        if not seller.id_document:
            raise Http404
        record(request.user, "seller.id_document.viewed", seller)
        name = PurePosixPath(seller.id_document.name).name
        response = FileResponse(
            seller.id_document.open("rb"),
            content_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
        )
        response["Cache-Control"] = "no-store"
        response["Content-Disposition"] = "inline"
        return response
