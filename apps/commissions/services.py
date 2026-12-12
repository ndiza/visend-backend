"""Commissions, retenues et versements (DEC-32, DEC-43, DEC-45, DEC-62, DEC-63, DEC-80, DEC-85).

Tant que le prestataire de versement n'est pas choisi (PD-08), l'admin effectue le virement
lui-même puis l'enregistre ici (prestataire « manual »).
"""

from datetime import datetime

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.accounts.selectors import payout_hold_until
from apps.commissions.models import Commission, Payout, SellerCharge
from apps.core.working_time import add_working_hours
from apps.orders.models import Order


class CommissionError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def create_commission(order: Order, *, settled_at: datetime) -> Commission | None:
    """Commission par exemplaire gardé (DEC-45), due 24 h ouvrées après l'encaissement (DEC-63).

    Les sommes dues par le vendeur sont retenues en premier, les plus anciennes d'abord ;
    le reste éventuel est reporté sur les commissions suivantes (DEC-85).
    """
    amount = sum(item.commission_due_xof for item in order.items.all())
    if amount == 0:
        return None
    with transaction.atomic():
        commission = Commission.objects.create(
            order=order,
            seller=order.seller,
            amount_xof=amount,
            due_at=add_working_hours(settled_at, 24),
        )
        available = amount
        for charge in (
            SellerCharge.objects.select_for_update()
            .filter(seller=order.seller)
            .order_by("created_at", "id")
        ):
            if available == 0:
                break
            take = min(available, charge.remaining_xof)
            if take:
                charge.settled_xof += take
                charge.save(update_fields=["settled_xof", "updated_at"])
                available -= take
        commission.deducted_xof = amount - available
        if commission.deducted_xof == amount:
            # Entièrement absorbée par une retenue : rien à verser.
            commission.status = Commission.Status.PAID
        commission.save(update_fields=["deducted_xof", "status", "updated_at"])
    return commission


def outstanding_charges_xof(seller: SellerProfile) -> int:
    """DEC-85 : montant restant dû, affiché au vendeur."""
    return sum(c.remaining_xof for c in seller.charges.all())


def create_payout(commissions: list[Commission], *, admin) -> Payout:
    """DEC-62, DEC-101 : l'admin valide le versement du jour d'un vendeur.

    Un seul versement par vendeur et par jour (un virement échoué ne compte pas), qui
    regroupe **toutes** ses commissions dues à ce moment-là.
    """
    if not commissions:
        raise CommissionError("empty_payout", "Choisissez au moins une commission.")
    if len({c.seller_id for c in commissions}) != 1:
        raise CommissionError("mixed_sellers", "Un versement concerne un seul vendeur.")
    with transaction.atomic():
        locked = list(
            Commission.objects.select_for_update()
            .filter(pk__in=[c.pk for c in commissions])
            .select_related("seller")
        )
        # Verrou sur le vendeur : deux validations simultanées ne font pas deux versements.
        seller = SellerProfile.objects.select_for_update().get(pk=locked[0].seller_id)
        if seller.status == SellerProfile.Status.SUSPENDED:
            # DEC-80 : commissions gelées jusqu'à la décision de l'admin (réactivation).
            raise CommissionError("seller_suspended", "Vendeur suspendu : commissions gelées.")
        now = timezone.now()
        hold_until = payout_hold_until(seller, now)
        if hold_until is not None:
            # DEC-158 : compte de versement modifié il y a moins de 72 h.
            raise CommissionError(
                "payout_account_recent_change",
                "Compte de versement modifié récemment : versement possible à partir du "
                f"{timezone.localtime(hold_until):%d/%m/%Y à %H:%M}.",
                {"available_from": hold_until.isoformat()},
            )
        if any(c.status != Commission.Status.DUE for c in locked):
            raise CommissionError("not_due", "Une des commissions n'est plus à verser.")
        all_due = set(
            Commission.objects.filter(seller=seller, status=Commission.Status.DUE).values_list(
                "pk", flat=True
            )
        )
        left_out = sorted(all_due - {c.pk for c in locked})
        if left_out:
            raise CommissionError(
                "all_due_required",
                "Le versement du jour regroupe toutes les commissions dues du vendeur.",
                {"missing_commission_ids": left_out},
            )
        today = timezone.localdate()
        if (
            Payout.objects.filter(seller=seller, created_at__date=today)
            .exclude(status=Payout.Status.FAILED)
            .exists()
        ):
            raise CommissionError(
                "daily_payout_exists",
                "Ce vendeur a déjà un versement aujourd'hui : "
                "les nouvelles commissions partiront demain.",
            )
        if not (seller.payout_wallet and seller.payout_phone):
            raise CommissionError("no_payout_account", "Le vendeur n'a pas de compte de versement.")
        now = timezone.now()
        payout = Payout.objects.create(
            seller=seller,
            amount_xof=sum(c.net_xof for c in locked),
            provider="manual",
            payout_wallet=seller.payout_wallet,
            payout_phone=seller.payout_phone,
            payout_account_name=seller.payout_account_name,
            approved_by=admin,
        )
        for c in locked:
            c.status = Commission.Status.APPROVED
            c.approved_by, c.approved_at, c.payout = admin, now, payout
            c.save(update_fields=["status", "approved_by", "approved_at", "payout", "updated_at"])
    return payout


def mark_payout_succeeded(payout: Payout, *, admin, provider_reference: str) -> Payout:
    """Le virement est fait : commissions versées, commandes en « Commission versée »."""
    from apps.orders.services import transition

    if not provider_reference.strip():
        raise CommissionError("reference_required", "Indiquez la référence du virement.")
    with transaction.atomic():
        payout = Payout.objects.select_for_update().get(pk=payout.pk)
        if payout.status in (Payout.Status.SUCCEEDED, Payout.Status.FAILED):
            raise CommissionError("payout_closed", "Ce versement est déjà clôturé.")
        payout.status = Payout.Status.SUCCEEDED
        payout.provider_reference = provider_reference.strip()
        payout.completed_at = timezone.now()
        payout.save()
        for c in payout.commissions.select_related("order"):
            c.status = Commission.Status.PAID
            c.save(update_fields=["status", "updated_at"])
            if c.order.status == Order.Status.PAID:
                transition(c.order, Order.Status.COMMISSION_PAID, actor=admin)
    return payout


def mark_payout_failed(payout: Payout, *, admin) -> Payout:
    """Échec : les commissions redeviennent à verser."""
    with transaction.atomic():
        payout = Payout.objects.select_for_update().get(pk=payout.pk)
        if payout.status in (Payout.Status.SUCCEEDED, Payout.Status.FAILED):
            raise CommissionError("payout_closed", "Ce versement est déjà clôturé.")
        payout.status = Payout.Status.FAILED
        payout.completed_at = timezone.now()
        payout.save()
        payout.commissions.update(
            status=Commission.Status.DUE,
            approved_by=None,
            approved_at=None,
            payout=None,
            updated_at=timezone.now(),
        )
    return payout
