"""Commandes rapides côté admin et employé (DEC-183).

- « Étape suivante » : fait avancer plusieurs commandes d'un coup (nouvelle → confirmée →
  en préparation → en livraison). Chaque commande passe par `transition`, dans sa propre
  transaction : une commande refusée n'empêche pas les autres d'avancer.
- « Livrée et payée » : une commande livrée en entier, montant prévu reçu. Enchaîne les
  étapes existantes (`record_delivery`, puis `confirm_cash_remittance` dans Dakar ou
  `confirm_mobile_payment` hors de Dakar) : stock, encaissement, commission et journal
  restent exactement ceux d'une saisie détaillée. Réservé aux livraisons sans problème ;
  refus, livraison partielle ou client absent passent par la commande détaillée.
"""

from django.db import transaction

from apps.audit.services import record
from apps.logistics.models import DeliveryAttempt
from apps.logistics.services import (
    confirm_cash_remittance,
    confirm_mobile_payment,
    delivery_quote,
    kept_total_xof,
    record_delivery,
)
from apps.orders.models import Order
from apps.orders.services import OrderError, transition

S = Order.Status

NEXT_STEP = {S.NEW: S.CONFIRMED, S.CONFIRMED: S.PREPARING, S.PREPARING: S.SHIPPING}
MAX_BULK = 200  # protège le serveur d'une liste démesurée


def advance_orders(
    public_ids: list, *, actor, carrier_kind: str = "", carrier_name: str = ""
) -> list[dict]:
    """Fait passer chaque commande à l'étape suivante. Renvoie un résultat par commande."""
    results = []
    for public_id in public_ids[:MAX_BULK]:
        order = Order.objects.filter(public_id=public_id).first()
        if order is None:
            results.append({"id": str(public_id), "ok": False, "code": "not_found"})
            continue
        target = NEXT_STEP.get(order.status)
        if target is None:
            results.append({"id": str(public_id), "ok": False, "code": "no_next_step"})
            continue
        if target == S.SHIPPING and not carrier_kind:
            results.append({"id": str(public_id), "ok": False, "code": "carrier_required"})
            continue
        before = {"status": order.status}
        try:
            with transaction.atomic():
                if target == S.SHIPPING:
                    order.carrier_kind = carrier_kind
                    order.carrier_name = carrier_name
                    order.save(update_fields=["carrier_kind", "carrier_name", "updated_at"])
                order = transition(order, target, actor=actor)
                record(
                    actor,
                    "order.transition",
                    order,
                    before=before,
                    after={"status": order.status, "bulk": True},
                )
        except OrderError as exc:
            results.append({"id": str(public_id), "ok": False, "code": exc.code})
            continue
        results.append({"id": str(public_id), "ok": True, "status": order.status})
    return results


def quick_settle(order: Order, *, actor, wallet: str = "", provider_reference: str = "") -> Order:
    """Livrée en entier et payée (montant prévu). Hors de Dakar, la référence du paiement
    Wave ou Orange Money reçu est obligatoire (DEC-58)."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        before = {"status": order.status}
        if order.status not in (S.SHIPPING, S.DELIVERED):
            raise OrderError(
                "invalid_transition",
                "« Livrée et payée » n'est possible que pour une commande en livraison.",
                {"status": order.status},
            )
        if not order.is_dakar and not (wallet and provider_reference.strip()):
            raise OrderError(
                "payment_reference_required",
                "Hors de Dakar, indiquez le moyen de paiement et la référence du paiement reçu.",
            )
        if order.status == S.SHIPPING:
            kept = {
                item.product.public_id: item.effective_quantity
                for item in order.items.select_related("product")
                if item.effective_quantity > 0
            }
            quote = delivery_quote(order, kept)
            record_delivery(
                order,
                admin=actor,
                outcome=DeliveryAttempt.Outcome.DELIVERED,
                kept=kept,
                amount_collected_xof=quote["to_collect_xof"] if order.is_dakar else None,
                note="Livrée et payée (raccourci)",
            )
            order.refresh_from_db()
        if order.is_dakar:
            order = confirm_cash_remittance(order, admin=actor)
        else:
            order = confirm_mobile_payment(
                order,
                admin=actor,
                wallet=wallet,
                provider_reference=provider_reference,
                amount_xof=kept_total_xof(order) + order.transport_fee_xof,
            )
        record(actor, "order.quick_settled", order, before=before, after={"status": order.status})
    return order
