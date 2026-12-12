"""Lectures sur le compte de versement du vendeur (DEC-158)."""

from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from apps.accounts.models import SellerProfile

PAYOUT_ACCOUNT_HOLD = timedelta(hours=72)  # DEC-158 : valeur confirmée, pas un réglage
# Devsecops #1 (relecture) : fenêtre glissante des plafonds de code, PROPOSITION — NON VALIDÉE.
PAYOUT_CHANGE_WINDOW = timedelta(hours=24)


def payout_hold_until(seller: SellerProfile, now: datetime | None = None) -> datetime | None:
    """Fin du blocage des versements, si le compte a été modifié il y a moins de 72 h.

    ``None`` : premier compte, compte déjà enregistré avant ce lot (H-1, H-4), ou blocage déjà
    écoulé — jamais une date passée."""
    if seller.payout_changed_at is None:
        return None
    now = now or timezone.now()
    until = seller.payout_changed_at + PAYOUT_ACCOUNT_HOLD
    return until if until > now else None


def _recent_journal_times(seller: SellerProfile, action: str, since: datetime) -> list[datetime]:
    """Instants d'un type d'événement journalisé pour ce vendeur depuis ``since`` (compté en
    base, jamais en cache : security-architecture §8)."""
    from apps.audit.models import AuditEvent

    object_type = SellerProfile._meta.label_lower
    object_id = str(seller.public_id)
    return list(
        AuditEvent.objects.filter(
            action=action, object_type=object_type, object_id=object_id, created_at__gte=since
        )
        .order_by("created_at")
        .values_list("created_at", flat=True)
    )


def payout_change_window_locked_until(
    seller: SellerProfile, now: datetime | None = None, *, include_sent: bool = True
) -> datetime | None:
    """Devsecops #1 : plafond glissant sur 24 h, par vendeur — au plus
    ``PAYOUT_CHANGE_MAX_CODES_PER_DAY`` codes envoyés (demandes + renvois) et au plus
    ``PAYOUT_CHANGE_MAX_FAILURES_PER_DAY`` échecs de code, comptés en base (journal
    d'audit). Renvoie la fin du blocage si l'un des deux plafonds est atteint.

    ``include_sent=False`` (bug relecture) : ``confirm`` ne doit jamais appliquer le plafond
    de codes *envoyés*, sinon le code qui atteint ce plafond (ex. le 3e) ne peut plus jamais
    être confirmé. Seul le plafond d'échecs s'applique à la confirmation."""
    now = now or timezone.now()
    since = now - PAYOUT_CHANGE_WINDOW
    failed = _recent_journal_times(seller, "payout_account.code_failed", since)
    candidates = []
    if include_sent:
        sent = _recent_journal_times(seller, "payout_account.code_sent", since)
        if len(sent) >= settings.PAYOUT_CHANGE_MAX_CODES_PER_DAY:
            candidates.append(sent[0] + PAYOUT_CHANGE_WINDOW)
    if len(failed) >= settings.PAYOUT_CHANGE_MAX_FAILURES_PER_DAY:
        candidates.append(failed[0] + PAYOUT_CHANGE_WINDOW)
    return max(candidates) if candidates else None


def payout_password_locked_until(
    seller: SellerProfile, now: datetime | None = None
) -> datetime | None:
    """Devsecops #2 : verrouillage après ``PAYOUT_PASSWORD_MAX_FAILURES`` échecs de mot de
    passe en ``PAYOUT_PASSWORD_LOCKOUT_SECONDS``, comptés en base (journal d'audit)."""
    now = now or timezone.now()
    window = timedelta(seconds=settings.PAYOUT_PASSWORD_LOCKOUT_SECONDS)
    failures = _recent_journal_times(seller, "payout_account.password_failed", now - window)
    if len(failures) >= settings.PAYOUT_PASSWORD_MAX_FAILURES:
        return failures[0] + window
    return None
