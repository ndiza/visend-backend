"""Authentification par session, même origine (ADR-0006) et vérification des vendeurs (DEC-75)."""

import contextlib

from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.accounts.models import SellerProfile
from apps.accounts.services import (
    AccountError,
    normalize_phone,
    register_seller,
    send_phone_code,
    submit_verification_documents,
    verify_phone,
)
from apps.core.exceptions import error_response
from apps.core.permissions import IsSeller
from apps.integrations.sms import SmsUnavailableError

_ERROR_STATUS = {"phone_taken": status.HTTP_409_CONFLICT, "code_resend_too_soon": 429}


def _account_error(request, exc: AccountError) -> Response:
    return error_response(
        request,
        _ERROR_STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST),
        exc.code,
        exc.message,
        exc.details,
    )


def _sms_unavailable(request) -> Response:
    return error_response(
        request,
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "sms_unavailable",
        "L'envoi de SMS est momentanément indisponible. Réessayez plus tard.",
    )


def me_payload(user) -> dict:
    """Ce que l'interface doit savoir de l'utilisateur connecté (rôle, état de vérification)."""
    data = {"id": str(user.public_id), "role": user.role, "username": user.username}
    profile = getattr(user, "seller_profile", None)
    if profile is not None:
        data["seller"] = {
            "full_name": profile.full_name,
            "phone": profile.phone,
            "legal_status": profile.legal_status,
            "status": profile.status,
            "review_note": profile.review_note,  # motif d'un refus ou d'une suspension
            "phone_verified": profile.phone_verified_at is not None,
            "documents_submitted": bool(profile.id_document) and bool(profile.payout_phone),
            "payout_wallet": profile.payout_wallet,
        }
    return data


_MeSerializer = inline_serializer(
    name="Me",
    fields={
        "id": serializers.UUIDField(),
        "role": serializers.ChoiceField(["seller", "admin"]),
        "username": serializers.CharField(),
        "seller": serializers.DictField(required=False),
    },
)


class CsrfView(APIView):
    """Pose le cookie CSRF que le frontend renvoie en en-tête (ADR-0006)."""

    permission_classes = [AllowAny]
    authentication_classes = []

    @method_decorator(ensure_csrf_cookie)
    @extend_schema(responses={204: None})
    def get(self, request):
        return Response(status=status.HTTP_204_NO_CONTENT)


class SignupSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=30)
    legal_status = serializers.ChoiceField(SellerProfile.LegalStatus.choices)
    password = serializers.CharField(write_only=True, max_length=128)
    accept_terms = serializers.BooleanField(help_text="Case « J'accepte les conditions » (DEC-90)")


@method_decorator(csrf_protect, name="dispatch")
class SignupView(APIView):
    """Inscription publique : crée TOUJOURS un e-commerçant (jamais d'admin) et envoie le code."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=SignupSerializer, responses={201: _MeSerializer})
    def post(self, request):
        payload = SignupSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            seller = register_seller(**payload.validated_data)
        except AccountError as exc:
            return _account_error(request, exc)
        except DjangoValidationError as exc:
            return error_response(
                request,
                400,
                "weak_password",
                "Mot de passe trop faible.",
                {"password": exc.messages},
            )
        except SmsUnavailableError:
            # Le compte est créé ; le vendeur pourra redemander le code plus tard.
            seller = None
        user = (
            seller.user
            if seller
            else authenticate(
                request,
                username=normalize_phone(payload.validated_data["phone"]),
                password=payload.validated_data["password"],
            )
        )
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        body = me_payload(user)
        if seller is None:
            body["warning"] = "sms_unavailable"
        return Response(body, status=status.HTTP_201_CREATED)


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(
        max_length=150, help_text="Téléphone (vendeur) ou identifiant"
    )
    password = serializers.CharField(write_only=True, max_length=128)


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=LoginSerializer, responses={200: _MeSerializer})
    def post(self, request):
        payload = LoginSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        identifier = payload.validated_data["identifier"].strip()
        with contextlib.suppress(AccountError):  # sinon : identifiant d'admin, pas un numéro
            identifier = normalize_phone(identifier)
        user = authenticate(
            request, username=identifier, password=payload.validated_data["password"]
        )
        if user is None:
            # Message neutre : on ne révèle pas si le compte existe.
            return error_response(request, 400, "invalid_credentials", "Identifiants incorrects.")
        login(request, user)
        return Response(me_payload(user))


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        logout(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=_MeSerializer)
    def get(self, request):
        return Response(me_payload(request.user))


class PhoneResendView(APIView):
    permission_classes = [IsSeller]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        try:
            send_phone_code(request.user.seller_profile)
        except AccountError as exc:
            return _account_error(request, exc)
        except SmsUnavailableError:
            return _sms_unavailable(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PhoneVerifySerializer(serializers.Serializer):
    code = serializers.CharField(max_length=10)


class PhoneVerifyView(APIView):
    permission_classes = [IsSeller]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=PhoneVerifySerializer, responses=_MeSerializer)
    def post(self, request):
        payload = PhoneVerifySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            verify_phone(request.user.seller_profile, payload.validated_data["code"])
        except AccountError as exc:
            return _account_error(request, exc)
        return Response(me_payload(request.user))


class VerificationDocumentsSerializer(serializers.Serializer):
    id_document = serializers.FileField()
    payout_wallet = serializers.ChoiceField(SellerProfile.PayoutWallet.choices)
    payout_phone = serializers.CharField(max_length=30)
    payout_account_name = serializers.CharField(max_length=150)


class SellerVerificationDocumentsView(APIView):
    """Dépôt de la CNI (stockage privé) et du compte de versement au nom du vendeur (DEC-75)."""

    permission_classes = [IsSeller]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(request=VerificationDocumentsSerializer, responses=_MeSerializer)
    def put(self, request):
        payload = VerificationDocumentsSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            submit_verification_documents(request.user.seller_profile, **payload.validated_data)
        except AccountError as exc:
            return _account_error(request, exc)
        request.user.refresh_from_db()
        return Response(me_payload(request.user))
