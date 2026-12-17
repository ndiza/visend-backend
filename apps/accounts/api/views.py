"""Authentification par session, même origine (ADR-0006) et vérification des vendeurs (DEC-75)."""

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.accounts.appeals import submit_appeal
from apps.accounts.models import SellerProfile, SuspensionAppeal
from apps.accounts.selectors import payout_hold_until
from apps.accounts.services import (
    AccountError,
    confirm_email,
    confirm_payout_change,
    register_seller,
    request_payout_change,
    resend_payout_change_code,
    reset_password,
    send_email_confirmation,
    send_password_reset,
    send_phone_code,
    set_payout_account,
    submit_verification_documents,
    verify_phone,
)
from apps.core.exceptions import error_response
from apps.core.masking import mask_email, mask_phone
from apps.core.permissions import IsSeller
from apps.integrations.sms import SmsUnavailableError

_ERROR_STATUS = {
    "phone_taken": status.HTTP_409_CONFLICT,
    "email_taken": status.HTTP_409_CONFLICT,
    "code_resend_too_soon": 429,
    "account_suspended": status.HTTP_403_FORBIDDEN,
    "payout_change_requires_confirmation": status.HTTP_409_CONFLICT,
    "no_payout_account": status.HTTP_409_CONFLICT,
    "no_pending_change": status.HTTP_404_NOT_FOUND,
    "payout_change_locked": 429,
    "payout_password_locked": 429,
    "payout_change_in_progress": status.HTTP_409_CONFLICT,
    # DEC-163 : contestation d'une suspension.
    "not_suspended": status.HTTP_409_CONFLICT,
    "appeal_pending": status.HTTP_409_CONFLICT,
    "no_pending_appeal": status.HTTP_409_CONFLICT,
}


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
    data = {
        "id": str(user.public_id),
        "role": user.role,
        "username": user.username,
        "email": user.email,
    }
    if user.role in ("admin", "staff"):
        data["full_name"] = user.first_name or user.username  # nom affiché dans l'en-tête
    profile = getattr(user, "seller_profile", None)
    if profile is not None:
        data["seller"] = {
            "full_name": profile.full_name,
            "phone": profile.phone,
            # DEC-116 : rappels « confirmez votre e-mail » et « ajoutez votre compte Wave ».
            "email_verified": profile.email_verified_at is not None,
            "payout_set": bool(profile.payout_wallet and profile.payout_phone),
            "legal_status": profile.legal_status,
            "status": profile.status,
            "review_note": profile.review_note,  # motif d'un refus ou d'une suspension
            "phone_verified": profile.phone_verified_at is not None,
            "documents_submitted": bool(profile.id_document) and bool(profile.payout_phone),
            "payout_wallet": profile.payout_wallet,
            # DEC-158 : blocage de 72 h après un changement de compte, numéro masqué.
            "payout_hold_until": payout_hold_until(profile),
            "payout_phone_masked": mask_phone(profile.payout_phone) if profile.payout_phone else "",
        }
    return data


_MeSerializer = inline_serializer(
    name="Me",
    fields={
        "id": serializers.UUIDField(),
        "role": serializers.ChoiceField(["seller", "admin", "staff"]),
        "full_name": serializers.CharField(required=False),
        "username": serializers.CharField(),
        "email": serializers.CharField(),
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
    email = serializers.CharField(max_length=254)
    phone = serializers.CharField(max_length=30)
    password = serializers.CharField(write_only=True, max_length=128)
    password_confirm = serializers.CharField(write_only=True, max_length=128)
    accept_terms = serializers.BooleanField(help_text="Case « J'accepte les conditions » (DEC-90)")

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError(
                {"password_confirm": "Les deux mots de passe ne sont pas identiques."}
            )
        return attrs


def _weak_password(request, exc: DjangoValidationError) -> Response:
    return error_response(
        request, 400, "weak_password", "Mot de passe trop faible.", {"password": exc.messages}
    )


@method_decorator(csrf_protect, name="dispatch")
class SignupView(APIView):
    """Inscription publique (DEC-116) : crée TOUJOURS un e-commerçant actif, jamais un admin,
    et envoie le lien de confirmation de l'e-mail.

    DEC-175 : la personne n'est pas connectée ; elle doit confirmer son adresse avant de se
    connecter. L'échec de l'envoi de l'e-mail (prestataire indisponible) ne doit jamais faire
    échouer l'inscription : `register_seller` avale cette erreur (voir `send_action_email`)."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=SignupSerializer, responses={201: _MeSerializer})
    def post(self, request):
        payload = SignupSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = {k: v for k, v in payload.validated_data.items() if k != "password_confirm"}
        try:
            seller = register_seller(**data)
        except AccountError as exc:
            return _account_error(request, exc)
        except DjangoValidationError as exc:
            return _weak_password(request, exc)
        return Response(me_payload(seller.user), status=status.HTTP_201_CREATED)


def _authenticate_by_email(request, email: str, password: str):
    """E-mail et mot de passe (DEC-116). `None` si le compte n'existe pas ou le mot de passe
    est faux : la même absence de réponse sert pour la connexion et pour le renvoi de l'e-mail
    de confirmation (DEC-175), afin de ne jamais révéler si un compte existe.

    Un compte inconnu calcule quand même un hachage du mot de passe reçu (jeté ensuite) : sans
    ça, cette réponse serait nettement plus rapide qu'un mot de passe faux sur un compte
    existant (le hachage, coûteux, ne serait jamais fait), ce qui permettrait de deviner si
    une adresse est inscrite rien qu'en mesurant le temps de réponse."""
    account = get_user_model().objects.filter(email__iexact=email.strip()).first()
    if account is None:
        make_password(password)
        return None
    return authenticate(request, username=account.username, password=password)


class LoginSerializer(serializers.Serializer):
    email = serializers.CharField(max_length=254, help_text="Adresse e-mail (DEC-116)")
    password = serializers.CharField(write_only=True, max_length=128)


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    """Connexion par e-mail et mot de passe (DEC-116), vendeurs comme admins.

    DEC-175 : un vendeur dont l'adresse n'est pas confirmée ne peut pas se connecter, même
    avec le bon mot de passe (`email_not_verified`, 403). Les admins et employés ne sont pas
    concernés (pas de `SellerProfile`)."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=LoginSerializer, responses={200: _MeSerializer})
    def post(self, request):
        payload = LoginSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        user = _authenticate_by_email(
            request, payload.validated_data["email"], payload.validated_data["password"]
        )
        if user is None:
            # Message neutre : on ne révèle pas si le compte existe.
            return error_response(
                request, 400, "invalid_credentials", "E-mail ou mot de passe incorrect."
            )
        profile = getattr(user, "seller_profile", None)
        if profile is not None and profile.email_verified_at is None:
            return error_response(
                request,
                403,
                "email_not_verified",
                "Confirmez d'abord votre adresse e-mail.",
            )
        login(request, user)
        return Response(me_payload(user))


class TokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=500)


@method_decorator(csrf_protect, name="dispatch")
class EmailConfirmView(APIView):
    """Lien reçu par e-mail : confirme l'adresse (DEC-116). Sans connexion nécessaire."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=TokenSerializer, responses={204: None})
    def post(self, request):
        payload = TokenSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            confirm_email(payload.validated_data["token"])
        except AccountError as exc:
            return _account_error(request, exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class EmailResendSerializer(serializers.Serializer):
    email = serializers.CharField(max_length=254)
    password = serializers.CharField(write_only=True, max_length=128)


@method_decorator(csrf_protect, name="dispatch")
class EmailResendView(APIView):
    """Renvoie le lien de confirmation de l'e-mail (DEC-175), utilisable sans être connecté :
    tant que l'adresse n'est pas confirmée, la connexion est refusée (`email_not_verified`),
    donc cette route ne peut pas demander une session. Le mot de passe est exigé, comme à la
    connexion, pour ne jamais révéler si un compte existe à partir de la seule adresse."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=EmailResendSerializer, responses={204: None})
    def post(self, request):
        payload = EmailResendSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        user = _authenticate_by_email(
            request, payload.validated_data["email"], payload.validated_data["password"]
        )
        if user is None:
            return error_response(
                request, 400, "invalid_credentials", "E-mail ou mot de passe incorrect."
            )
        profile = getattr(user, "seller_profile", None)
        if profile is not None and profile.email_verified_at is None:
            try:
                send_email_confirmation(user)
            except AccountError as exc:
                return _account_error(request, exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordForgotSerializer(serializers.Serializer):
    email = serializers.CharField(max_length=254)


@method_decorator(csrf_protect, name="dispatch")
class PasswordForgotView(APIView):
    """Mot de passe oublié : même réponse que le compte existe ou non (pas de fuite)."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=PasswordForgotSerializer, responses={204: None})
    def post(self, request):
        payload = PasswordForgotSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        send_password_reset(payload.validated_data["email"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=64)
    token = serializers.CharField(max_length=128)
    password = serializers.CharField(write_only=True, max_length=128)
    password_confirm = serializers.CharField(write_only=True, max_length=128)

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError(
                {"password_confirm": "Les deux mots de passe ne sont pas identiques."}
            )
        return attrs


@method_decorator(csrf_protect, name="dispatch")
class PasswordResetView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=PasswordResetSerializer, responses={204: None})
    def post(self, request):
        payload = PasswordResetSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            reset_password(data["uid"], data["token"], data["password"])
        except AccountError as exc:
            return _account_error(request, exc)
        except DjangoValidationError as exc:
            return _weak_password(request, exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PayoutAccountSerializer(serializers.Serializer):
    wallet = serializers.ChoiceField(SellerProfile.PayoutWallet.choices)
    phone = serializers.CharField(max_length=30)
    account_name = serializers.CharField(max_length=150)


class SellerPayoutAccountView(APIView):
    """« Compte » : compte Wave ou Orange Money pour recevoir les commissions (DEC-116)."""

    permission_classes = [IsSeller]

    @extend_schema(request=PayoutAccountSerializer, responses=_MeSerializer)
    def put(self, request):
        payload = PayoutAccountSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            set_payout_account(request.user.seller_profile, **payload.validated_data)
        except AccountError as exc:
            return _account_error(request, exc)
        return Response(me_payload(request.user))


_PayoutChangeResponseSerializer = inline_serializer(
    name="PayoutAccountChangeResponse",
    fields={
        "changed": serializers.BooleanField(),
        "email_hint": serializers.CharField(required=False),
        "expires_at": serializers.DateTimeField(required=False),
        "resend_after_seconds": serializers.IntegerField(required=False),
    },
)


def _payout_change_response(request, change) -> Response:
    if change is None:
        return Response({"changed": False})
    return Response(
        {
            "changed": True,
            "email_hint": mask_email(request.user.email),
            "expires_at": change.expires_at,
            "resend_after_seconds": settings.PAYOUT_CODE_RESEND_SECONDS,
        },
        status=status.HTTP_202_ACCEPTED,
    )


def _payout_code_error(request, exc: AccountError) -> Response:
    if exc.code == "email_unavailable":
        return error_response(request, 503, exc.code, exc.message, exc.details)
    return _account_error(request, exc)


class PayoutAccountChangeRequestSerializer(serializers.Serializer):
    wallet = serializers.ChoiceField(SellerProfile.PayoutWallet.choices)
    phone = serializers.CharField(max_length=30)
    account_name = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, max_length=128)


class SellerPayoutAccountChangeView(APIView):
    """DEC-158 : changement d'un compte de versement déjà enregistré (mot de passe puis code)."""

    permission_classes = [IsSeller]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(
        request=PayoutAccountChangeRequestSerializer, responses=_PayoutChangeResponseSerializer
    )
    def post(self, request):
        payload = PayoutAccountChangeRequestSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        try:
            change = request_payout_change(
                request.user.seller_profile,
                password=data["password"],
                wallet=data["wallet"],
                phone=data["phone"],
                account_name=data["account_name"],
            )
        except AccountError as exc:
            return _payout_code_error(request, exc)
        return _payout_change_response(request, change)


class SellerPayoutAccountChangeResendView(APIView):
    permission_classes = [IsSeller]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=None, responses=_PayoutChangeResponseSerializer)
    def post(self, request):
        try:
            change = resend_payout_change_code(request.user.seller_profile)
        except AccountError as exc:
            return _payout_code_error(request, exc)
        return _payout_change_response(request, change)


class PayoutAccountChangeConfirmSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=10)


class SellerPayoutAccountChangeConfirmView(APIView):
    permission_classes = [IsSeller]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=PayoutAccountChangeConfirmSerializer, responses=_MeSerializer)
    def post(self, request):
        payload = PayoutAccountChangeConfirmSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            updated = confirm_payout_change(
                request.user.seller_profile, code=payload.validated_data["code"]
            )
        except AccountError as exc:
            return _account_error(request, exc)
        # `request.user.seller_profile` est en cache depuis le début de la requête : on y
        # remet le profil à jour pour que `me_payload` reflète le changement.
        request.user.seller_profile = updated
        return Response(me_payload(request.user))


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


class SuspensionAppealSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    overdue = serializers.SerializerMethodField()

    class Meta:
        model = SuspensionAppeal
        fields = [
            "id",
            "text",
            "created_at",
            "respond_by",
            "status",
            "response",
            "responded_at",
            "overdue",
        ]

    def get_overdue(self, appeal) -> bool:
        return (
            appeal.status == SuspensionAppeal.Status.PENDING and timezone.now() > appeal.respond_by
        )


class SuspensionAppealCreateSerializer(serializers.Serializer):
    # Les règles exactes (texte requis, 1 000 caractères max) sont vérifiées par
    # `submit_appeal`, pour renvoyer les codes d'erreur métier attendus (`text_required`,
    # `text_too_long`), comme les autres services de ce module.
    text = serializers.CharField(required=False, allow_blank=True, max_length=10_000)


_SuspensionStateSerializer = inline_serializer(
    "SellerSuspensionAppealState",
    {
        "suspended": serializers.BooleanField(),
        "reason": serializers.CharField(),
        "suspended_at": serializers.DateTimeField(allow_null=True),
        "can_appeal": serializers.BooleanField(),
        "current": SuspensionAppealSerializer(allow_null=True),
    },
)


class SellerSuspensionAppealView(APIView):
    """DEC-163 : un vendeur suspendu peut contester, l'admin répond sous 5 jours (DEC-174)."""

    permission_classes = [IsSeller]

    @extend_schema(responses=_SuspensionStateSerializer)
    def get(self, request):
        seller = request.user.seller_profile
        # DEC-163 : seule la contestation de la suspension EN COURS compte. `suspended_at`
        # est la copie de `reviewed_at` au dépôt (conception §4.3) : une contestation d'une
        # suspension précédente (levée puis suspendu de nouveau, ou maintenue puis suspendu
        # de nouveau) ne doit jamais réapparaître ici.
        current = (
            seller.suspension_appeals.filter(suspended_at=seller.reviewed_at)
            .order_by("-created_at")
            .first()
            if seller.reviewed_at is not None
            else None
        )
        suspended = seller.status == SellerProfile.Status.SUSPENDED
        pending = current is not None and current.status == SuspensionAppeal.Status.PENDING
        return Response(
            {
                "suspended": suspended,
                "reason": seller.review_note,
                # `.isoformat()` directement (pas le datetime brut) : la représentation JSON
                # de DRF transformerait `+00:00` en `Z`, alors que l'écran compare à la valeur
                # ISO exacte de `reviewed_at` (L4-B-57).
                "suspended_at": seller.reviewed_at.isoformat() if suspended else None,
                "can_appeal": suspended and not pending,
                "current": SuspensionAppealSerializer(current).data if current else None,
            }
        )

    @extend_schema(
        request=SuspensionAppealCreateSerializer, responses={201: SuspensionAppealSerializer}
    )
    def post(self, request):
        payload = SuspensionAppealCreateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            appeal = submit_appeal(
                request.user.seller_profile, text=payload.validated_data.get("text", "")
            )
        except AccountError as exc:
            return _account_error(request, exc)
        return Response(SuspensionAppealSerializer(appeal).data, status=status.HTTP_201_CREATED)
