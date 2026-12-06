"""Paiement en ligne des abonnements (DEC-124 Bictorys, DEC-133 SasPay).

Le prestataire actif est choisi par PAYMENT_PROVIDER (« bictorys » ou « saspay »).
1. Le vendeur choisit un niveau : on crée un abonnement « en attente » et son paiement
   « en attente », puis la page de paiement du prestataire (Wave, Orange Money, carte).
2. Le prestataire nous avise (webhook authentifié, enregistré une seule fois) :
   - Bictorys : montant et devise de l'avis recontrôlés, puis activation ;
   - SasPay : l'avis n'est qu'un signal ; l'état de chaque paiement en attente est relu chez
     SasPay avec notre clé (source de vérité) avant activation.
   - Même niveau ou niveau inférieur à un abonnement en cours : il démarre à la fin de
     celui-ci (DEC-130 : la descente prend effet à l'échéance).
   - Niveau supérieur : tout de suite, jusqu'à la même échéance, au prorata (DEC-130).
   - Sinon (premier abonnement, abonnement coupé) : un mois, tout de suite.
Le retour du navigateur n'active jamais rien (il peut être falsifié).
"""

import uuid
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.core.working_time import add_months
from apps.integrations import bictorys, saspay
from apps.integrations.models import ProviderEvent
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.proration import UPGRADE, live_subscription, quote
from apps.subscriptions.selectors import latest_paid_period
from apps.subscriptions.services import SubscriptionError
from apps.subscriptions.welcome import schedule_welcome_email

PROVIDER = "bictorys"  # nom historique, gardé pour les paiements Bictorys
BICTORYS, SASPAY = "bictorys", "saspay"
SASPAY_RECONCILE_WINDOW_DAYS = 2  # paiements en attente relus chez SasPay


def active_provider() -> str:
    return SASPAY if settings.PAYMENT_PROVIDER == SASPAY else BICTORYS


def is_available() -> bool:
    """Le paiement en ligne est-il proposé ? (sinon, l'interface propose WhatsApp)"""
    return saspay.is_configured() if active_provider() == SASPAY else bictorys.is_configured()


def start_checkout(seller: SellerProfile, level: int) -> str:
    """Crée la demande de paiement d'un mois au niveau choisi ; renvoie le lien Bictorys."""
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise SubscriptionError("account_suspended", "Votre compte est suspendu.")
    plan = SubscriptionPlan.objects.filter(level=level, is_active=True).first()
    if plan is None:
        raise SubscriptionError("unknown_level", "Niveau inconnu.")
    provider = active_provider()
    if not is_available():
        raise SubscriptionError(
            "online_payment_unavailable", "Le paiement en ligne n'est pas encore disponible."
        )
    offer = quote(seller, plan, timezone.now())
    if offer.amount_due_xof <= 0:
        raise SubscriptionError("unknown_level", "Ce changement de niveau n'est pas possible.")
    reference = str(uuid.uuid4())
    with transaction.atomic():
        subscription = Subscription.objects.create(
            seller=seller,
            plan=plan,
            price_xof=offer.amount_due_xof,
            status=Subscription.Status.PENDING,
            # Montée de niveau : l'échéance est fixée dès maintenant (celle de la période en
            # cours) ; le début sera l'instant du paiement confirmé.
            ends_at=offer.ends_at if offer.kind == UPGRADE else None,
        )
        payment = SubscriptionPayment.objects.create(
            subscription=subscription,
            provider=provider,
            provider_reference=reference,
            amount_xof=offer.amount_due_xof,
        )
    back = f"{settings.FRONTEND_URL}/app/abonnement"
    if provider == SASPAY:
        try:
            checkout = saspay.create_checkout(
                amount_xof=offer.amount_due_xof,
                reference=reference,
                return_url=f"{back}?paiement=ok",
                customer={
                    "name": seller.full_name,
                    "email": seller.user.email or "",
                    "phone": seller.phone,
                },
                description=f"Abonnement Access Digital Groupe - Niveau {plan.level}",
            )
        except saspay.SaspayUnavailableError as exc:
            _close(reference, failed=True, provider=SASPAY)
            raise SubscriptionError("online_payment_unavailable", str(exc)) from exc
        # La session SasPay devient la référence : c'est elle qu'on relit chez SasPay.
        payment.provider_reference = checkout["session_id"]
        payment.save(update_fields=["provider_reference", "updated_at"])
        return checkout["link"]
    try:
        checkout = bictorys.create_checkout(
            amount_xof=offer.amount_due_xof,
            reference=reference,
            success_url=f"{back}?paiement=ok",
            error_url=f"{back}?paiement=echec",
            customer={
                "name": seller.full_name,
                "phone": int("".join(c for c in seller.phone if c.isdigit()) or 0),
                "email": seller.user.email or None,
                "country": "SN",
                "locale": "fr-FR",
            },
        )
    except bictorys.BictorysUnavailableError as exc:
        _close(reference, failed=True)
        raise SubscriptionError("online_payment_unavailable", str(exc)) from exc
    return checkout["link"]


def handle_webhook(payload: dict) -> str:
    """Traite un avis Bictorys déjà authentifié. Renvoie ce qui a été fait (journal, tests)."""
    event_id = str(payload.get("id") or "")
    if not event_id:
        return "ignored"
    try:
        with transaction.atomic():
            event = ProviderEvent.objects.create(
                provider=PROVIDER,
                event_id=event_id,
                event_type=str(payload.get("status", "")),
                payload=payload,
            )
    except IntegrityError:
        return "duplicate"  # avis rejoué : aucun effet

    status = payload.get("status")
    reference = str(payload.get("paymentReference") or "")
    if status == "succeeded":

        def matches(payment):  # anti-fraude : montant et devise attendus
            return payload.get("amount") == payment.amount_xof and payload.get("currency") == "XOF"

        outcome = _activate(
            reference, provider=BICTORYS, method=str(payload.get("pspName", "")), check=matches
        )
    elif status in ("failed", "cancelled"):
        outcome = "failed" if _close(reference, failed=True) else "unknown"
    else:
        outcome = "ignored"
    event.processed_at = timezone.now()
    event.save(update_fields=["processed_at"])
    return outcome


def handle_saspay_webhook(payload: dict) -> list[str]:
    """Avis SasPay déjà authentifié : enregistré une fois, puis relecture des paiements."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    event_type = str(payload.get("event") or "")
    event_id = f"{data.get('id') or ''}:{event_type}"
    if not data.get("id") or not event_type.startswith("transaction."):
        return ["ignored"]
    try:
        with transaction.atomic():
            event = ProviderEvent.objects.create(
                provider=SASPAY, event_id=event_id, event_type=event_type, payload=payload
            )
    except IntegrityError:
        return ["duplicate"]  # avis rejoué : aucun effet
    outcomes = reconcile_saspay()
    event.processed_at = timezone.now()
    event.save(update_fields=["processed_at"])
    return outcomes


def reconcile_saspay(seller: SellerProfile | None = None) -> list[str]:
    """Relit chez SasPay chaque paiement en attente récent (d'un vendeur, ou de tous)."""
    since = timezone.now() - timedelta(days=SASPAY_RECONCILE_WINDOW_DAYS)
    pending = SubscriptionPayment.objects.filter(
        provider=SASPAY, status=SubscriptionPayment.Status.PENDING, created_at__gte=since
    )
    if seller is not None:
        pending = pending.filter(subscription__seller=seller)
    outcomes = []
    for reference in pending.values_list("provider_reference", flat=True)[:50]:
        try:
            state = saspay.session_status(reference)
        except saspay.SaspayUnavailableError:
            outcomes.append("unreachable")
            continue
        if state["status"] == "PAID" and state["transaction_status"] == "SUCCESS":
            outcomes.append(_activate(reference, provider=SASPAY, method=""))
        elif state["status"] in ("EXPIRED", "CANCELLED") or state["transaction_status"] in (
            "FAILED",
            "CANCELLED",
        ):
            outcomes.append(
                "failed" if _close(reference, failed=True, provider=SASPAY) else "unknown"
            )
        else:
            outcomes.append("pending")
    return outcomes


def _activate(reference: str, *, provider: str, method: str, check=None) -> str:
    with transaction.atomic():
        payment = (
            SubscriptionPayment.objects.select_for_update()
            .select_related("subscription__plan", "subscription__seller")
            .filter(provider=provider, provider_reference=reference)
            .first()
        )
        if payment is None:
            return "unknown"
        if payment.status != SubscriptionPayment.Status.PENDING:
            return "already_processed"
        if check is not None and not check(payment):
            return "amount_mismatch"
        subscription = payment.subscription
        seller = SellerProfile.objects.select_for_update().get(pk=subscription.seller_id)
        now = timezone.now()
        current = live_subscription(seller, now)
        is_upgrade = subscription.ends_at is not None  # fixée au départ (DEC-130)
        if is_upgrade:
            if subscription.ends_at <= now:
                # Payé après l'échéance visée : rien n'est activé, l'admin tranche (journal).
                payment.status = SubscriptionPayment.Status.SUCCEEDED
                payment.paid_at = now
                payment.save(update_fields=["status", "paid_at", "updated_at"])
                subscription.status = Subscription.Status.CANCELLED
                subscription.save(update_fields=["status", "updated_at"])
                record(
                    None,
                    "subscription.upgrade_paid_too_late",
                    seller,
                    after={"level": subscription.plan_id, "amount_xof": payment.amount_xof},
                )
                return "upgrade_too_late"
            starts_at, ends_at = now, subscription.ends_at
        else:
            continues = current is not None and subscription.plan_id <= current.plan_id
            # B2/H5 : ancré sur la période payée la plus lointaine (pas sur « current », qui
            # peut être une période plus ancienne déjà dépassée par un renouvellement payé en
            # avance), sinon un deuxième paiement le même jour recrée la même période.
            anchor = latest_paid_period(seller) if continues else None
            starts_at = anchor.ends_at if anchor is not None else now
            ends_at = add_months(starts_at, 1)
        Subscription.objects.filter(seller=seller, status=Subscription.Status.ACTIVE).update(
            status=Subscription.Status.EXPIRED
        )
        subscription.starts_at = starts_at
        subscription.ends_at = ends_at
        subscription.status = Subscription.Status.ACTIVE
        subscription.save(update_fields=["starts_at", "ends_at", "status", "updated_at"])
        payment.status = SubscriptionPayment.Status.SUCCEEDED
        payment.paid_at = now
        payment.save(update_fields=["status", "paid_at", "updated_at"])
        record(
            None,
            "subscription.paid_online",
            seller,
            after={
                "level": subscription.plan_id,
                "starts_at": starts_at.isoformat(),
                "ends_at": subscription.ends_at.isoformat(),
                "amount_xof": payment.amount_xof,
                "provider": provider,
                "method": method,
            },
        )
        schedule_welcome_email(subscription)  # DEC-157 : premier abonnement seulement
    return "activated"


def _close(reference: str, *, failed: bool, provider: str = BICTORYS) -> bool:
    payment = SubscriptionPayment.objects.filter(
        provider=provider, provider_reference=reference, status=SubscriptionPayment.Status.PENDING
    ).first()
    if payment is None:
        return False
    payment.status = SubscriptionPayment.Status.FAILED
    payment.save(update_fields=["status", "updated_at"])
    Subscription.objects.filter(pk=payment.subscription_id).update(
        status=Subscription.Status.CANCELLED
    )
    return True
