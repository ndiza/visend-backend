from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import generics, serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.exceptions import error_response
from apps.core.permissions import IsSeller
from apps.integrations import bictorys, saspay
from apps.integrations.saspay import logger as saspay_logger
from apps.subscriptions.models import Subscription, SubscriptionPlan, TrainingLink
from apps.subscriptions.online import fee_quote_for
from apps.subscriptions.online import is_available as online_payment_available
from apps.subscriptions.periods import quotes_for
from apps.subscriptions.selectors import catalog_access_for, renewal_reminder
from apps.subscriptions.welcome import mark_welcome_seen, show_welcome

_AccessSerializer = inline_serializer(
    name="SellerAccess",
    fields={
        "level": serializers.IntegerField(allow_null=True),
        "commission_below_xof": serializers.IntegerField(
            allow_null=True,
            help_text="DEC-136 : commissions visibles sous ce montant ; null = sans limite",
        ),
        "trial_only": serializers.BooleanField(
            help_text="DEC-137 : essai gratuit, seuls les produits cochés par l'admin"
        ),
        "subscription_state": serializers.ChoiceField(
            ["none", "trial", "active", "grace", "expired"]
        ),
        "ends_at": serializers.DateTimeField(allow_null=True),
        "grace_until": serializers.DateTimeField(allow_null=True),
        "can_order": serializers.BooleanField(),
        "reason": serializers.CharField(),
        "renewal_reminder": serializers.ChoiceField(
            ["soon", "today"],
            allow_null=True,
            help_text="Rappel : 2 jours avant l'échéance ou le jour même (DEC-120)",
        ),
        "can_upgrade": serializers.BooleanField(
            help_text="Un niveau supérieur existe : encart « Passez au niveau supérieur » (DEC-83)"
        ),
        "show_welcome": serializers.BooleanField(
            help_text="DEC-157 : message de bienvenue du premier abonnement, pas encore fermé"
        ),
        "online_payment": serializers.BooleanField(
            help_text="DEC-124/DEC-133 : paiement en ligne disponible (sinon, WhatsApp)"
        ),
    },
)


class SellerAccessView(APIView):
    """État d'accès du vendeur, pour les bannières de l'interface (DEC-70, DEC-73, DEC-75)."""

    permission_classes = [IsSeller]

    @extend_schema(responses=_AccessSerializer)
    def get(self, request):
        access = catalog_access_for(request.user.seller_profile)
        return Response(
            {
                "level": access.level,
                "commission_below_xof": access.commission_below_xof,
                "trial_only": access.trial_only,
                "subscription_state": access.subscription_state,
                "ends_at": access.ends_at,
                "grace_until": access.grace_until,
                "can_order": access.can_order,
                "reason": access.reason,
                "renewal_reminder": renewal_reminder(request.user.seller_profile, access),
                # DEC-83 : l'encart disparaît au niveau le plus haut (aucun produit nommé).
                "can_upgrade": access.level is not None
                and SubscriptionPlan.objects.filter(
                    is_active=True, level__gt=access.level
                ).exists(),
                "online_payment": online_payment_available(),
                "show_welcome": show_welcome(request.user.seller_profile),
            }
        )


class SellerSubscriptionRowSerializer(serializers.ModelSerializer):
    """Une ligne de l'historique de facturation du vendeur (sans référence interne)."""

    level = serializers.IntegerField(source="plan.level")
    payments = serializers.SerializerMethodField()

    class Meta:
        model = Subscription
        fields = ["level", "price_xof", "starts_at", "ends_at", "status", "replaced_at", "payments"]

    def get_payments(self, sub) -> list[dict]:
        # DEC-125 : chaque paiement réussi a un reçu, numéroté dans l'ordre des paiements.
        # DEC-178 : frais et total payé affichés quand ils ont été enregistrés (MoneyFusion,
        # depuis ce changement) ; sinon, aucun frais (``total_xof`` retombe sur ``amount_xof``).
        return [
            {
                "receipt_number": f"AD-{p.paid_at:%Y}-{p.pk:06d}" if p.paid_at else None,
                "amount_xof": p.amount_xof,
                "fee_xof": p.fee_xof or 0,
                "total_xof": p.total_xof if p.total_xof is not None else p.amount_xof,
                "provider": p.provider,
                "paid_at": p.paid_at,
            }
            for p in sub.payments.filter(status="succeeded").order_by("created_at")
        ]


class SellerSubscriptionHistoryView(APIView):
    """Historique de facturation du vendeur connecté (page « Mon abonnement »).

    Isolation : uniquement les abonnements de ``request.user`` ; aucun identifiant en entrée.
    """

    permission_classes = [IsSeller]

    @extend_schema(responses=SellerSubscriptionRowSerializer(many=True))
    def get(self, request):
        history = (
            request.user.seller_profile.subscriptions.select_related("plan")
            .prefetch_related("payments")
            .order_by("-starts_at", "-id")
        )
        return Response(SellerSubscriptionRowSerializer(history, many=True).data)


class CheckoutSerializer(serializers.Serializer):
    level = serializers.IntegerField(min_value=1)


class SellerCheckoutView(APIView):
    """DEC-124 : démarre le paiement en ligne d'un mois d'abonnement ; renvoie le lien Bictorys."""

    permission_classes = [IsSeller]

    @extend_schema(
        request=CheckoutSerializer,
        responses=inline_serializer("CheckoutResponse", {"checkout_url": serializers.URLField()}),
    )
    def post(self, request):
        from apps.subscriptions.online import start_checkout
        from apps.subscriptions.services import SubscriptionError

        payload = CheckoutSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            link = start_checkout(request.user.seller_profile, payload.validated_data["level"])
        except SubscriptionError as exc:
            code = {"online_payment_unavailable": 503, "payment_pending": 409}.get(exc.code, 400)
            return error_response(request, code, exc.code, exc.message, exc.details)
        return Response({"checkout_url": link}, status=201)


class BictorysWebhookView(APIView):
    """Avis de paiement Bictorys. Toujours 200 une fois authentifié (Bictorys réessaie sinon)."""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(request=None, responses=None)
    def post(self, request):
        import json

        from apps.subscriptions.online import handle_webhook

        raw = request.body
        if not bictorys.webhook_is_authentic(request.headers, raw):
            return Response(status=401)
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            return Response(status=200)
        if isinstance(payload, dict):
            handle_webhook(payload)
        return Response(status=200)


class QuoteSerializer(serializers.Serializer):
    level = serializers.IntegerField()
    kind = serializers.ChoiceField(["new", "renew", "upgrade", "downgrade"])
    monthly_price_xof = serializers.IntegerField()
    amount_due_xof = serializers.IntegerField()
    starts_at = serializers.DateTimeField(allow_null=True)
    ends_at = serializers.DateTimeField(allow_null=True)
    current_level = serializers.IntegerField(allow_null=True)
    allowed = serializers.BooleanField(help_text="DEC-138 : false si descente avant 3 mois")
    available_from = serializers.DateTimeField(
        allow_null=True, help_text="DEC-138 : date à partir de laquelle la descente est possible"
    )
    payment_fee_xof = serializers.IntegerField(
        help_text="DEC-178 : frais ajoutés au moment de payer en ligne (0 si aucun, ou l'admin)"
    )
    total_to_pay_xof = serializers.IntegerField(
        help_text="DEC-178 : montant dû + frais, c'est lui qui est envoyé au prestataire"
    )


class SellerSubscriptionOptionsView(APIView):
    """DEC-168 : prix de chaque niveau pour le vendeur connecté, maintenant. Une montée de
    niveau se paie au prorata, effet immédiat ; une descente prend effet à l'échéance, au prix
    plein du niveau inférieur."""

    permission_classes = [IsSeller]

    @extend_schema(responses=QuoteSerializer(many=True))
    def get(self, request):
        seller = request.user.seller_profile
        quotes = quotes_for(seller, timezone.now())
        for row in quotes:
            # DEC-178 : frais calculés côté serveur uniquement, jamais par le client.
            row["payment_fee_xof"], row["total_to_pay_xof"] = fee_quote_for(row["amount_due_xof"])
        return Response(QuoteSerializer(quotes, many=True).data)


class SaspayWebhookView(APIView):
    """Avis SasPay (DEC-133). Signature HMAC vérifiée ; ensuite toujours 200 (sinon SasPay
    réessaie). L'avis déclenche la relecture des paiements en attente chez SasPay."""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(request=None, responses=None)
    def post(self, request):
        import json

        from apps.subscriptions.online import handle_saspay_webhook

        raw = request.body
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            payload = None
        if not saspay.webhook_is_authentic(request.headers, raw):
            # Non signé ou mal signé (dont le message de test de SasPay à la création du
            # webhook, qui exige une réponse 2xx) : 200 mais AUCUN effet. Seuls les avis signés
            # sont traités ; l'état est de toute façon relu chez SasPay avant toute activation.
            saspay_logger.warning(
                "Avis SasPay non authentifié ignoré : événement=%s, clés=%s, en-têtes=%s",
                payload.get("event") if isinstance(payload, dict) else None,
                sorted(payload)[:10] if isinstance(payload, dict) else type(payload).__name__,
                sorted(h for h in request.headers if h.lower().startswith("x-")),
            )
            return Response(status=200)
        if isinstance(payload, dict):
            handle_saspay_webhook(payload)
        return Response(status=200)


class MoneyfusionWebhookView(APIView):
    """Avis MoneyFusion (DEC-169). Aucune signature documentée : toujours 200, et l'avis n'agit
    que comme un signal (voir `apps.subscriptions.online.handle_moneyfusion_webhook`)."""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(request=None, responses=None)
    def post(self, request):
        import json

        from apps.subscriptions.online import handle_moneyfusion_webhook

        try:
            payload = json.loads(request.body or b"{}")
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            handle_moneyfusion_webhook(payload)
        return Response(status=200)


class SellerPaymentSyncView(APIView):
    """Au retour de la page de paiement : relit chez le prestataire les paiements en attente
    du vendeur connecté (au cas où l'avis n'est pas encore arrivé). Jamais d'activation sur la
    seule parole du navigateur : l'état vient du prestataire."""

    permission_classes = [IsSeller]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        from apps.subscriptions.online import reconcile_pending_payments

        # Relit chaque prestataire configuré (pas seulement celui actif) : un paiement laissé
        # en attente par un ancien prestataire, après un changement de PAYMENT_PROVIDER, doit
        # aussi pouvoir se clôturer ou s'activer ici (incident du 14/12/2026).
        reconcile_pending_payments(request.user.seller_profile)
        return Response(status=204)


class SellerTrainingLinkSerializer(serializers.ModelSerializer):
    level = serializers.IntegerField(source="level_id")

    class Meta:
        model = TrainingLink
        fields = ["id", "level", "title", "url"]


class SellerTrainingLinksView(generics.ListAPIView):
    """DEC-141 : liens de formation du niveau du vendeur et des niveaux inférieurs, seulement
    avec un abonnement payé en cours (ni pendant l'essai, ni après la coupure)."""

    permission_classes = [IsSeller]
    serializer_class = SellerTrainingLinkSerializer
    pagination_class = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return TrainingLink.objects.none()
        access = catalog_access_for(self.request.user.seller_profile)
        if access.level is None or access.subscription_state not in ("active", "grace"):
            return TrainingLink.objects.none()
        return TrainingLink.objects.filter(is_active=True, level_id__lte=access.level).order_by(
            "level", "position", "id"
        )


class SellerWelcomeSeenView(APIView):
    """DEC-157 : le vendeur ferme le message de bienvenue ; il ne revient plus."""

    permission_classes = [IsSeller]

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        mark_welcome_seen(request.user.seller_profile)
        return Response(status=204)
