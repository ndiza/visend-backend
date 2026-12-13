"""Lectures sur le droit d'écrire dans la messagerie et sur les quotas de fichiers (DEC-162).

Conception §3.5 : `write_access` dit si le vendeur peut écrire (abonnement en cours, y compris
les 5 jours de grâce DEC-145/166/168) ; `daily_usage` compte ses pièces jointes acceptées
depuis minuit UTC (= heure de Dakar, le Sénégal est en UTC+0 toute l'année).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from django.db.models import Count, Sum
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.messaging.models import Message, MessageAttachment
from apps.subscriptions.selectors import catalog_access_for


@dataclass(frozen=True)
class WriteAccess:
    allowed: bool
    reason: str  # "ok" | "account_suspended" | "no_subscription" | "subscription_expired"


def write_access(seller: SellerProfile, now: datetime | None = None) -> WriteAccess:
    """DEC-162 : écriture réservée à un vendeur `approved` dont l'abonnement est « en cours »
    (actif ou dans les 5 jours qui suivent l'échéance, H-17). Un vendeur suspendu est toujours
    refusé, même abonné (le motif l'emporte sur l'état de l'abonnement)."""
    now = now or timezone.now()
    if seller.status == SellerProfile.Status.SUSPENDED:
        return WriteAccess(False, "account_suspended")
    access = catalog_access_for(seller, now)
    if seller.status == SellerProfile.Status.APPROVED and access.subscription_state in (
        "active",
        "grace",
    ):
        return WriteAccess(True, "ok")
    if access.subscription_state == "expired":
        return WriteAccess(False, "subscription_expired")
    return WriteAccess(False, "no_subscription")


def day_bounds(now: datetime) -> tuple[datetime, datetime]:
    """Début et fin (exclue) du jour courant, à minuit UTC (= heure de Dakar, H-20)."""
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def daily_usage(seller: SellerProfile, now: datetime | None = None) -> tuple[int, int]:
    """Nombre et poids (octets) des pièces jointes **acceptées** envoyées par ce vendeur
    depuis minuit UTC, en une seule requête agrégée (exigence de performance de la conception)."""
    now = now or timezone.now()
    start, _ = day_bounds(now)
    totals = MessageAttachment.objects.filter(
        message__conversation__seller=seller,
        message__sender=Message.Sender.SELLER,
        created_at__gte=start,
    ).aggregate(count=Count("id"), total=Sum("size_bytes"))
    return totals["count"] or 0, totals["total"] or 0
