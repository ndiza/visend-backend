"""Paiement en ligne des abonnements par Bictorys (DEC-124).

1. Le vendeur choisit un niveau : on crée un abonnement « en attente » et son paiement
   « en attente », puis la page de paiement Bictorys (Wave, Orange Money, carte).
2. Bictorys nous avise (webhook) : avis authentifié, enregistré une seule fois, montant et
   devise recontrôlés, puis l'abonnement d'un mois est activé.
   - Même niveau ou niveau inférieur à un abonnement en cours : il démarre à la fin de
     celui-ci (DEC-130 : la descente prend effet à l'échéance).
   - Niveau supérieur : tout de suite, jusqu'à la même échéance, au prorata (DEC-130).
   - Sinon (premier abonnement, abonnement coupé) : un mois, tout de suite.
Le retour du navigateur n'active jamais rien (il peut être falsifié).
"""

import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.core.working_time import add_months
from apps.integrations import bictorys
from apps.integrations.models import ProviderEvent
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.proration import UPGRADE, live_subscription, quote
from apps.subscriptions.services import SubscriptionError

PROVIDER = "bictorys"


def start_checkout(seller: SellerProfile, level: int) -> str:
    """Crée la demande de paiement d'un mois au niveau choisi ; renvoie le lien Bictorys."""
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise SubscriptionError("account_suspended", "Votre compte est suspendu.")
    plan = SubscriptionPlan.objects.filter(level=level, is_active=True).first()
    if plan is None:
        raise SubscriptionError("unknown_level", "Niveau inconnu.")
    if not bictorys.is_configured():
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
        SubscriptionPayment.objects.create(
            subscription=subscription,
            provider=PROVIDER,
            provider_reference=reference,
            amount_xof=offer.amount_due_xof,
        )
    back = f"{settings.FRONTEND_URL}/app/abonnement"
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
        outcome = _activate(reference, payload)
    elif status in ("failed", "cancelled"):
        outcome = "failed" if _close(reference, failed=True) else "unknown"
    else:
        outcome = "ignored"
    event.processed_at = timezone.now()
    event.save(update_fields=["processed_at"])
    return outcome


def _activate(reference: str, payload: dict) -> str:
    with transaction.atomic():
        payment = (
            SubscriptionPayment.objects.select_for_update()
            .select_related("subscription__plan", "subscription__seller")
            .filter(provider=PROVIDER, provider_reference=reference)
            .first()
        )
        if payment is None:
            return "unknown"
        if payment.status != SubscriptionPayment.Status.PENDING:
            return "already_processed"
        # Anti-fraude : le montant et la devise doivent être ceux que nous attendons.
        if payload.get("amount") != payment.amount_xof or payload.get("currency") != "XOF":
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
            starts_at = current.ends_at if continues else now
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
                "provider": PROVIDER,
                "method": str(payload.get("pspName", "")),
            },
        )
    return "activated"


def _close(reference: str, *, failed: bool) -> bool:
    payment = SubscriptionPayment.objects.filter(
        provider=PROVIDER, provider_reference=reference, status=SubscriptionPayment.Status.PENDING
    ).first()
    if payment is None:
        return False
    payment.status = SubscriptionPayment.Status.FAILED
    payment.save(update_fields=["status", "updated_at"])
    Subscription.objects.filter(pk=payment.subscription_id).update(
        status=Subscription.Status.CANCELLED
    )
    return True
