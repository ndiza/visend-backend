"""Corrections de stock par l'admin : entrée de marchandise ou correction, toujours motivées.

Chaque correction écrit un mouvement de stock (ajout seul) et une ligne de journal (DEC-97).
"""

from django.db import transaction
from django.db.models import F

from apps.audit.services import record
from apps.catalog.models import Product
from apps.inventory.models import StockMovement


class StockError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


KINDS = {"entry": StockMovement.Reason.ENTRY, "correction": StockMovement.Reason.CORRECTION}


def adjust_stock(product: Product, *, admin, kind: str, delta: int, reason: str) -> Product:
    """Ajoute (entrée) ou corrige (+/-) le stock disponible. Jamais en dessous de zéro."""
    reason = (reason or "").strip()
    if kind not in KINDS:
        raise StockError("invalid_kind", "Type de mouvement inconnu.")
    if not reason:
        raise StockError("reason_required", "Indiquez le motif du mouvement de stock.")
    if delta == 0:
        raise StockError("zero_delta", "La quantité ne peut pas être nulle.")
    if kind == "entry" and delta < 0:
        raise StockError("entry_must_add", "Une entrée en stock ajoute des produits.")
    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk)
        before = locked.stock_available
        if before + delta < 0:
            raise StockError(
                "stock_negative",
                "Le stock ne peut pas devenir négatif.",
                {"available": before, "delta": delta},
            )
        Product.objects.filter(pk=locked.pk).update(stock_available=F("stock_available") + delta)
        StockMovement.objects.create(
            product=locked, delta=delta, reason=KINDS[kind], author=admin, note=reason[:255]
        )
        locked.refresh_from_db()
        record(
            admin,
            "product.stock_adjusted",
            locked,
            before={"stock": before},
            after={"stock": locked.stock_available, "delta": delta, "kind": kind, "note": reason},
        )
    return locked
