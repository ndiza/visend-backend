"""Litiges du vendeur (DEC-122) : ouverture par le vendeur, réponse et clôture par l'admin.

Aucun effet sur l'argent ni sur le stock. Chaque étape est écrite au journal d'audit.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.orders.models import Dispute, Order
from apps.orders.services import OrderError


def open_dispute(seller: SellerProfile, *, order_public_id, reason: str, message: str) -> Dispute:
    message = (message or "").strip()
    if reason not in Dispute.Reason.values:
        raise OrderError("invalid_reason", "Choisissez un motif.")
    if not message:
        raise OrderError("message_required", "Expliquez le problème en quelques mots.")
    # Isolation : une commande d'un autre vendeur est « introuvable ».
    order = Order.objects.filter(seller=seller, public_id=order_public_id).first()
    if order is None:
        raise OrderError("not_found", "Commande introuvable.")
    # DEC-163 : un vendeur suspendu garde ses litiges sur une commande antérieure à la
    # suspension en cours, mais ne peut pas en ouvrir un sur une commande plus récente.
    if (
        seller.status == SellerProfile.Status.SUSPENDED
        and seller.reviewed_at is not None
        and order.created_at >= seller.reviewed_at
    ):
        raise OrderError(
            "dispute_after_suspension",
            "Litige impossible sur cette commande pendant la suspension.",
        )
    try:
        with transaction.atomic():
            dispute = Dispute.objects.create(
                order=order, seller=seller, reason=reason, message=message[:1000]
            )
    except IntegrityError as exc:
        raise OrderError(
            "dispute_already_open", "Un litige est déjà en cours pour cette commande."
        ) from exc
    record(seller.user, "dispute.opened", dispute, after={"order": order.code, "reason": reason})
    return dispute


def close_dispute(admin, dispute: Dispute, *, status: str, response: str) -> Dispute:
    response = (response or "").strip()
    if status not in (Dispute.Status.RESOLVED, Dispute.Status.REJECTED):
        raise OrderError("invalid_status", "Choisissez « Résolu » ou « Refusé ».")
    if not response:
        raise OrderError("response_required", "Écrivez une réponse au vendeur.")
    with transaction.atomic():
        locked = Dispute.objects.select_for_update().get(pk=dispute.pk)
        if locked.status != Dispute.Status.OPEN:
            raise OrderError("dispute_closed", "Ce litige est déjà clos.")
        locked.status = status
        locked.admin_response = response[:1000]
        locked.closed_by = admin
        locked.closed_at = timezone.now()
        locked.save()
    record(admin, "dispute.closed", locked, before={"status": "open"}, after={"status": status})
    return locked
