"""Livraison et encaissement (F-LOG-01, SC-35, SC-36).

Règles appliquées :
- DEC-43, DEC-57 : le client ne paie que ce qu'il garde ; refus partiel possible.
- DEC-50 : dans Dakar, le livreur encaisse le prix des produits gardés, en espèces.
- DEC-46, DEC-47 : la remise des espèces est confirmée par l'admin ; elle déclenche le délai.
- DEC-51, DEC-53, DEC-56, DEC-58 : hors de Dakar, paiement mobile des produits gardés + transport
  (dû en entier) ; sa réception déclenche le délai. Au lancement, l'admin confirme lui-même.
- DEC-69 : un échec de livraison ne libère pas le stock (retour au dépôt : étape « Retournée »).
- DEC-84, DEC-85 : refus total hors de Dakar → aller-retour (2 × tarif de la ville) dû par le
  vendeur, sauf pendant les 3 mois qui suivent son inscription. Pas de retenue dans Dakar.
- DEC-91 : en cas de refus partiel, les produits refusés ne reviennent en stock qu'à leur retour
  au dépôt, confirmé par l'admin (confirm_refused_return), comme pour un échec de livraison.
"""

from uuid import UUID

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.catalog.models import Product
from apps.commissions.models import SellerCharge
from apps.commissions.services import create_commission
from apps.core.working_time import add_months
from apps.inventory.models import StockMovement
from apps.logistics.models import CashRemittance, DeliveryAttempt, MobilePayment
from apps.orders.models import Order
from apps.orders.services import OrderError, transition

S = Order.Status
REFUSAL_GRACE_MONTHS = 3  # DEC-85


def kept_total_xof(order: Order) -> int:
    return sum(i.unit_price_xof * (i.quantity_kept or 0) for i in order.items.all())


def record_delivery(
    order: Order,
    *,
    admin,
    outcome: str,
    kept: dict[UUID, int] | None = None,
    amount_collected_xof: int | None = None,
    note: str = "",
) -> Order:
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.status != S.SHIPPING:
            raise OrderError(
                "invalid_transition",
                "La commande n'est pas en livraison.",
                {"status": order.status},
            )
        if outcome not in DeliveryAttempt.Outcome.values:
            raise OrderError("invalid_outcome", "Résultat de livraison inconnu.")
        if outcome == DeliveryAttempt.Outcome.DELIVERED:
            _record_kept_items(order, admin, kept or {})
            if order.is_dakar:
                # DEC-134 : le livreur encaisse les produits gardés et la livraison.
                expected = kept_total_xof(order) + order.transport_fee_xof
                if amount_collected_xof != expected:
                    raise OrderError(
                        "amount_mismatch",
                        "Le montant encaissé ne correspond pas aux produits et à la livraison.",
                        {"expected_xof": expected, "received_xof": amount_collected_xof},
                    )
                CashRemittance.objects.create(
                    order=order, amount_collected_xof=expected, collected_at=timezone.now()
                )
            DeliveryAttempt.objects.create(
                order=order, outcome=outcome, note=note, recorded_by=admin
            )
            return transition(order, S.DELIVERED, actor=admin)

        DeliveryAttempt.objects.create(order=order, outcome=outcome, note=note, recorded_by=admin)
        if outcome == DeliveryAttempt.Outcome.REFUSED:
            _charge_refusal(order)
        return transition(order, S.DELIVERY_FAILED, actor=admin)


def _checked_kept(order: Order, kept: dict[UUID, int]) -> dict:
    """Une quantité gardée par produit, entre 0 et la quantité commandée."""
    items = {i.product.public_id: i for i in order.items.select_related("product")}
    if set(kept) != set(items):
        raise OrderError(
            "kept_items_required",
            "Indiquez la quantité gardée pour chaque produit.",
            {"products": [str(p) for p in items]},
        )
    for public_id, quantity in kept.items():
        if not 0 <= quantity <= items[public_id].effective_quantity:
            raise OrderError(
                "invalid_kept_quantity",
                "Quantité gardée impossible.",
                {"product": str(public_id), "ordered": items[public_id].effective_quantity},
            )
    return items


def delivery_quote(order: Order, kept: dict[UUID, int]) -> dict:
    """Montant à encaisser pour ces quantités gardées, avant toute saisie (SC-35, SC-36).

    Mêmes calculs que la saisie : produits gardés (DEC-43) + livraison de la commande, due en
    entier (DEC-43, DEC-134, DEC-135) ; commission par exemplaire gardé (DEC-45). Ne modifie rien.
    """
    items = _checked_kept(order, kept)
    products = sum(items[pid].unit_price_xof * qty for pid, qty in kept.items())
    nothing_kept = sum(kept.values()) == 0
    return {
        "products_xof": products,
        "transport_xof": order.transport_fee_xof,
        # Refus total : le client ne paie rien (DEC-84, DEC-85 pour la suite).
        "to_collect_xof": 0 if nothing_kept else products + order.transport_fee_xof,
        "commission_xof": sum(items[pid].unit_commission_xof * qty for pid, qty in kept.items()),
        "nothing_kept": nothing_kept,
    }


def _record_kept_items(order: Order, admin, kept: dict[UUID, int]) -> None:
    items = _checked_kept(order, kept)
    if sum(kept.values()) == 0:
        raise OrderError("nothing_kept", "Aucun produit gardé : enregistrez un refus total.")
    for public_id, quantity in kept.items():
        item = items[public_id]
        item.quantity_kept = quantity
        item.save(update_fields=["quantity_kept"])
    # DEC-91 : les produits refusés restent hors stock jusqu'à leur retour au dépôt.


def confirm_refused_return(order: Order, *, admin) -> Order:
    """DEC-91 : les produits refusés d'une livraison partielle sont revenus au dépôt."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.refused_returned_at is not None:
            raise OrderError(
                "refused_already_returned", "Le retour de ces produits est déjà enregistré."
            )
        if not order.is_partially_delivered:
            raise OrderError(
                "no_refused_items", "Cette commande n'a pas de produits refusés à la livraison."
            )
        for item in order.items.order_by("product_id"):
            refused = item.effective_quantity - item.quantity_kept
            if refused:
                Product.objects.filter(pk=item.product_id).update(
                    stock_available=F("stock_available") + refused
                )
                StockMovement.objects.create(
                    product_id=item.product_id,
                    delta=refused,
                    reason=StockMovement.Reason.RETURN,
                    order=order,
                    author=admin,
                    note="Produits refusés revenus au dépôt",
                )
        order.refused_returned_at = timezone.now()
        order.save(update_fields=["refused_returned_at", "updated_at"])
    return order


def _charge_refusal(order: Order) -> None:
    if order.is_dakar or order.transport_fee_xof == 0:
        return  # DEC-85 : pas de retenue dans Dakar
    free_until = add_months(order.seller.created_at, REFUSAL_GRACE_MONTHS)
    if timezone.now() < free_until:
        return  # DEC-84 : à la charge de VISEND pendant les 3 premiers mois
    SellerCharge.objects.get_or_create(
        order=order,
        reason=SellerCharge.Reason.REFUSAL_TRANSPORT,
        defaults={"seller": order.seller, "amount_xof": 2 * order.transport_fee_xof},
    )


def confirm_cash_remittance(order: Order, *, admin) -> Order:
    """Dans Dakar : l'admin confirme que le livreur a remis les espèces (DEC-46)."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        remittance = CashRemittance.objects.select_for_update().filter(order=order).first()
        if order.status != S.DELIVERED or remittance is None:
            raise OrderError(
                "invalid_transition", "Aucun encaissement en attente pour cette commande."
            )
        if remittance.remitted_at:
            raise OrderError("already_remitted", "Remise déjà confirmée.")
        now = timezone.now()
        remittance.remitted_at, remittance.confirmed_by = now, admin
        remittance.save(update_fields=["remitted_at", "confirmed_by", "updated_at"])
        order = transition(order, S.PAID, actor=admin)
        create_commission(order, settled_at=now)
    return order


def confirm_mobile_payment(
    order: Order, *, admin, wallet: str, provider_reference: str, amount_xof: int
) -> Order:
    """Hors de Dakar : paiement reçu sur le compte de VISEND, confirmé par l'admin (DEC-58)."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.is_dakar or order.status != S.DELIVERED:
            raise OrderError(
                "invalid_transition", "Aucun paiement mobile attendu pour cette commande."
            )
        expected = kept_total_xof(order) + order.transport_fee_xof  # DEC-43 : livraison en entier
        if amount_xof != expected:
            raise OrderError(
                "amount_mismatch",
                "Le montant reçu ne correspond pas.",
                {"expected_xof": expected, "received_xof": amount_xof},
            )
        now = timezone.now()
        MobilePayment.objects.create(
            order=order,
            provider=f"manual-{wallet}",
            provider_reference=provider_reference.strip(),
            amount_xof=amount_xof,
            status=MobilePayment.Status.SUCCEEDED,
            confirmed_at=now,
            confirmed_by=admin,
        )
        order = transition(order, S.PAID, actor=admin)
        create_commission(order, settled_at=now)
    return order


def record_customer_return(order: Order, *, admin, returned: dict) -> Order:
    """DEC-126 : produits gardés puis rendus par le client, revenus au dépôt.

    - Stock : les exemplaires rendus reviennent en stock.
    - Commission pas encore validée : la part rendue est retenue sur cette commande (annulée).
    - Commission déjà validée ou versée : la part rendue devient une retenue sur les
      prochaines commissions (même mécanisme que DEC-85).
    Le remboursement du client se fait hors plateforme ; l'admin voit le montant des produits.
    """
    from apps.commissions.models import Commission

    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        commission = Commission.objects.select_for_update().filter(order=order).first()
        if commission is None:
            raise OrderError(
                "not_paid_yet", "Le retour après paiement se saisit une fois la commande payée."
            )
        items = {str(i.product.public_id): i for i in order.items.select_related("product")}
        to_return = {pid: int(q) for pid, q in returned.items() if int(q) > 0}
        if not to_return:
            raise OrderError("nothing_returned", "Indiquez au moins un produit rendu.")
        value_xof = 0
        for pid, quantity in to_return.items():
            item = items.get(str(pid))
            if item is None:
                raise OrderError("unknown_product", "Produit absent de cette commande.")
            if item.quantity_returned + quantity > (item.quantity_kept or 0):
                raise OrderError(
                    "too_many_returned",
                    "On ne peut pas rendre plus que ce que le client a gardé.",
                    {"product": str(pid), "kept": item.quantity_kept or 0},
                )
            item.quantity_returned += quantity
            item.save(update_fields=["quantity_returned"])
            value_xof += item.unit_commission_xof * quantity
            Product.objects.filter(pk=item.product_id).update(
                stock_available=F("stock_available") + quantity
            )
            StockMovement.objects.create(
                product_id=item.product_id,
                delta=quantity,
                reason=StockMovement.Reason.RETURN,
                order=order,
                author=admin,
                note="Produits rendus par le client après paiement",
            )

        remaining = value_xof
        if commission.status == Commission.Status.DUE:
            take = min(remaining, commission.net_xof)
            commission.deducted_xof += take
            if commission.deducted_xof == commission.amount_xof:
                commission.status = Commission.Status.PAID  # plus rien à verser
            commission.save(update_fields=["deducted_xof", "status", "updated_at"])
            remaining -= take
        if remaining:
            charge, created = SellerCharge.objects.get_or_create(
                order=order,
                reason=SellerCharge.Reason.CUSTOMER_RETURN,
                defaults={"seller": order.seller, "amount_xof": remaining},
            )
            if not created:
                charge.amount_xof += remaining
                charge.save(update_fields=["amount_xof", "updated_at"])
    return order
