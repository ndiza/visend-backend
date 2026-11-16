import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.accounts.models import SellerProfile
from apps.core.models import TimeStampedModel


class Payout(TimeStampedModel):
    """Versement à un vendeur, pour une ou plusieurs commissions (DEC-62 : un clic ou par lot).

    Validé par un admin au lancement (DEC-62). Idempotent grâce à idempotency_key (BR-PAY-09).
    Prestataire à choisir (PD-08, critère DEC-61). Coordonnées figées au moment du versement.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "En attente"
        PROCESSING = "processing", "En cours"
        SUCCEEDED = "succeeded", "Réussi"
        FAILED = "failed", "Échoué"

    seller = models.ForeignKey(SellerProfile, on_delete=models.PROTECT, related_name="payouts")
    amount_xof = models.PositiveBigIntegerField()
    provider = models.CharField(max_length=32)
    idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    provider_reference = models.CharField(max_length=128, blank=True)
    payout_wallet = models.CharField(max_length=16)
    payout_phone = models.CharField(max_length=20)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending", "processing", "succeeded", "failed"]),
                name="payout_status_valid",
            ),
            models.CheckConstraint(condition=Q(amount_xof__gt=0), name="payout_amount_positive"),
        ]


class Commission(TimeStampedModel):
    """Commission due au vendeur sur une commande payée (DEC-32, DEC-43, DEC-45).

    Montant = somme des commissions par exemplaire gardé. Échéance : 24 h ouvrées après la
    remise des espèces (Dakar, DEC-46) ou la réception du paiement (hors Dakar, DEC-56), selon
    DEC-63. Le calcul est fait par commissions.services.
    """

    class Status(models.TextChoices):
        DUE = "due", "Due"
        APPROVED = "approved", "Validée par l'admin"
        PAID = "paid", "Versée"

    order = models.OneToOneField(
        "orders.Order", on_delete=models.PROTECT, related_name="commission"
    )
    seller = models.ForeignKey(SellerProfile, on_delete=models.PROTECT, related_name="commissions")
    amount_xof = models.PositiveBigIntegerField()
    due_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DUE)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    payout = models.ForeignKey(
        Payout, on_delete=models.PROTECT, null=True, blank=True, related_name="commissions"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["due", "approved", "paid"]),
                name="commission_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(amount_xof__gt=0), name="commission_amount_positive"
            ),
            # DEC-62 : rien n'est versé sans validation d'un admin.
            models.CheckConstraint(
                condition=Q(status="due") | Q(approved_by__isnull=False, approved_at__isnull=False),
                name="commission_approved_by_admin",
            ),
            models.CheckConstraint(
                condition=~Q(status="paid") | Q(payout__isnull=False),
                name="commission_paid_has_payout",
            ),
        ]
        indexes = [models.Index(fields=["status", "due_at"], name="commission_due_queue_idx")]
