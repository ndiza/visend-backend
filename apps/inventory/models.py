from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.catalog.models import Product
from apps.core.models import AppendOnlyModel


class StockMovement(AppendOnlyModel):
    """Mouvement du stock disponible (non réservé), en ajout seul (BR-PAY-10, principe 4).

    - Réservation à la création de la commande : delta négatif (DEC-66).
    - Libération à l'annulation, ou retour au dépôt : delta positif. Jamais à l'échec de
      livraison (DEC-69). Les produits refusés reviennent en stock (DEC-43).
    - Un produit gardé par le client ne crée pas de mouvement : il était déjà réservé.
    """

    class Reason(models.TextChoices):
        ENTRY = "entry", "Entrée en stock"
        CORRECTION = "correction", "Correction"
        RESERVATION = "reservation", "Réservation (commande créée)"
        RELEASE = "release", "Libération (annulation)"
        RETURN = "return", "Retour au dépôt"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="stock_movements")
    delta = models.IntegerField()
    reason = models.CharField(max_length=16, choices=Reason.choices)
    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__in=["entry", "correction", "reservation", "release", "return"]),
                name="stock_movement_reason_valid",
            ),
            models.CheckConstraint(condition=~Q(delta=0), name="stock_movement_delta_not_zero"),
            # Sens imposé par le motif.
            models.CheckConstraint(
                condition=~Q(reason="reservation") | Q(delta__lt=0),
                name="stock_movement_reservation_negative",
            ),
            models.CheckConstraint(
                condition=~Q(reason__in=["entry", "release", "return"]) | Q(delta__gt=0),
                name="stock_movement_increase_positive",
            ),
            # Les mouvements liés à une commande portent la référence de cette commande.
            models.CheckConstraint(
                condition=~Q(reason__in=["reservation", "release", "return"])
                | Q(order__isnull=False),
                name="stock_movement_order_required",
            ),
        ]
        indexes = [
            models.Index(fields=["product", "created_at"], name="stock_movement_history_idx")
        ]
