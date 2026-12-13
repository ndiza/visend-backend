"""Contestation d'une suspension (DEC-163). Délai de réponse : 5 jours ouvrés (DEC-63).

Hypothèses appliquées en l'absence de validation du fondateur (faciles à changer) :
- Seule l'admin voit et traite les contestations (jamais l'employé, A-10).
- Une nouvelle contestation redevient possible après une réponse « maintenue » (H-21).
- Pas d'e-mail à la suspension elle-même (Q-15, hors DEC-163).
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile, SuspensionAppeal
from apps.accounts.services import AccountError, reactivate_seller
from apps.audit.services import record
from apps.core.working_time import add_working_hours
from apps.integrations.email import send_action_email

APPEAL_RESPONSE_WORKING_HOURS = 5 * 24  # DEC-163 : 5 jours ouvrés
TEXT_MAX_LENGTH = 1_000


def submit_appeal(seller: SellerProfile, *, text: str) -> SuspensionAppeal:
    if seller.status != SellerProfile.Status.SUSPENDED:
        raise AccountError("not_suspended", "Votre compte n'est pas suspendu.")
    text = (text or "").strip()
    if not text:
        raise AccountError("text_required", "Écrivez votre contestation.")
    if len(text) > TEXT_MAX_LENGTH:
        raise AccountError(
            "text_too_long", f"Texte trop long ({TEXT_MAX_LENGTH} caractères maximum)."
        )
    now = timezone.now()
    try:
        with transaction.atomic():
            # Verrou sur le vendeur (même ordre que `reactivate_seller`/`_review`) : deux
            # soumissions simultanées se déroulent l'une après l'autre, jamais en parallèle.
            locked_seller = SellerProfile.objects.select_for_update().get(pk=seller.pk)
            if locked_seller.status != SellerProfile.Status.SUSPENDED:
                raise AccountError("not_suspended", "Votre compte n'est pas suspendu.")
            if SuspensionAppeal.objects.filter(
                seller=locked_seller, status=SuspensionAppeal.Status.PENDING
            ).exists():
                raise AccountError("appeal_pending", "Une contestation est déjà en cours.")
            appeal = SuspensionAppeal.objects.create(
                seller=locked_seller,
                # Date sûre si `reviewed_at` est vide (donnée historique) : pas de 500.
                suspended_at=locked_seller.reviewed_at or now,
                text=text,
                respond_by=add_working_hours(now, APPEAL_RESPONSE_WORKING_HOURS),
            )
            record(
                seller.user,
                "appeal.submitted",
                appeal,
                after={"respond_by": appeal.respond_by.isoformat()},
            )
    except IntegrityError:
        # Filet de sécurité (contrainte `appeal_one_pending_per_seller`) : le verrou ci-dessus
        # rend ce cas improbable, gardé pour ne jamais répondre 500 sur une vraie course.
        raise AccountError("appeal_pending", "Une contestation est déjà en cours.") from None
    _notify_admins_of_new_appeal(appeal)
    return appeal


def _notify_admins_of_new_appeal(appeal: SuspensionAppeal) -> None:
    """H-23 : notifie les admins actifs avec une adresse e-mail (le fondateur aujourd'hui).
    Un échec n'empêche jamais l'enregistrement de la contestation."""
    respond_by = timezone.localtime(appeal.respond_by).strftime("%d/%m/%Y à %H:%M")
    admins = (
        get_user_model()
        .objects.filter(role=get_user_model().Role.ADMIN, is_active=True)
        .exclude(email="")
    )
    for admin in admins:
        sent = send_action_email(
            to=admin.email,
            subject="Nouvelle contestation de suspension",
            greeting="Bonjour,",
            intro=(
                f"{appeal.seller.full_name} conteste sa suspension. "
                f"Réponse attendue avant le {respond_by}."
            ),
            action_label="Voir la fiche vendeur",
            link=f"{settings.FRONTEND_URL}/admin/vendeurs/{appeal.seller.public_id}",
            outro="Access Digital Groupe",
        )
        if not sent:
            record(None, "appeal.notify_failed", appeal)


def answer_appeal(
    admin, appeal: SuspensionAppeal, *, decision: str, response: str
) -> SuspensionAppeal:
    if decision not in (SuspensionAppeal.Status.LIFTED, SuspensionAppeal.Status.UPHELD):
        raise AccountError("invalid_decision", "Choisissez « levée » ou « maintenue ».")
    response = (response or "").strip()
    if not response:
        raise AccountError("response_required", "Écrivez une réponse au vendeur.")
    with transaction.atomic():
        # Verrou sur le vendeur avant la contestation (même ordre que `reactivate_seller`,
        # appelé juste en dessous pour « levée » : évite un verrou croisé entre cette route et
        # une réactivation directe de l'admin, qui pourrait sinon se bloquer mutuellement).
        locked_seller = SellerProfile.objects.select_for_update().get(pk=appeal.seller_id)
        locked = SuspensionAppeal.objects.select_for_update().get(pk=appeal.pk)
        if locked.status != SuspensionAppeal.Status.PENDING:
            raise AccountError("no_pending_appeal", "Aucune contestation en attente.")
        locked.status = decision
        locked.response = response[:TEXT_MAX_LENGTH]
        locked.responded_by = admin
        locked.responded_at = timezone.now()
        locked.save()
        if decision == SuspensionAppeal.Status.LIFTED:
            # DEC-163 : « levée » réactive le vendeur dans la même transaction.
            reactivate_seller(locked_seller, admin)
        record(admin, "appeal.answered", locked, after={"decision": decision})
    _notify_seller_of_response(locked)
    return locked


def _notify_seller_of_response(appeal: SuspensionAppeal) -> None:
    decision_label = "levée" if appeal.status == SuspensionAppeal.Status.LIFTED else "maintenue"
    sent = send_action_email(
        to=appeal.seller.user.email,
        subject="Réponse à votre contestation",
        greeting="Bonjour,",
        intro=f"Votre suspension a été {decision_label}.",
        paragraphs=(appeal.response,),
        action_label="Ouvrir mon espace",
        link=f"{settings.FRONTEND_URL}/app",
        outro="Access Digital Groupe",
    )
    if not sent:
        record(None, "appeal.notify_failed", appeal)


def close_pending_appeal_on_reactivation(seller: SellerProfile, admin) -> None:
    """A-9 : une réactivation directe (hors réponse à une contestation) clôt une contestation
    en attente, en « levée »."""
    pending = (
        SuspensionAppeal.objects.select_for_update()
        .filter(seller=seller, status=SuspensionAppeal.Status.PENDING)
        .first()
    )
    if pending is None:
        return
    pending.status = SuspensionAppeal.Status.LIFTED
    pending.response = "Votre compte a été réactivé."
    pending.responded_by = admin
    pending.responded_at = timezone.now()
    pending.save()
    record(admin, "appeal.auto_lifted", pending, after={"decision": "lifted"})
