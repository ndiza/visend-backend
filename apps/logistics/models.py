from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.models import AppendOnlyModel, TimeStampedModel


class DeliveryZone(TimeStampedModel):
    """Tarif de livraison payé par le client final, en plus des produits (DEC-134, DEC-135).

    Zones 1 à 5 : quartiers de Dakar. Zone 0 : forfait unique hors de Dakar. L'admin modifie
    les prix ; un tarif est figé sur la commande à sa création.
    """

    OUTSIDE_DAKAR = 0
    DEFAULT_DAKAR = 5  # DEC-134 : quartier absent de la liste → tarif de la zone 5

    number = models.PositiveSmallIntegerField(primary_key=True)
    fee_xof = models.PositiveBigIntegerField()

    class Meta:
        ordering = ["number"]
        constraints = [
            models.CheckConstraint(condition=Q(number__lte=5), name="delivery_zone_0_to_5"),
        ]

    @property
    def is_dakar(self) -> bool:
        return self.number != self.OUTSIDE_DAKAR

    @property
    def label(self) -> str:
        return f"Zone {self.number}" if self.is_dakar else "Hors de Dakar"

    def __str__(self):
        return f"{self.label} ({self.fee_xof} XOF)"


class DeliveryCity(TimeStampedModel):
    """Lieu de livraison tenu par l'admin : quartier de Dakar ou ville hors de Dakar.

    Son tarif vient de sa zone (DEC-134, DEC-135) ; `is_dakar` suit toujours la zone.
    """

    name = models.CharField(max_length=100, unique=True)
    zone = models.ForeignKey(DeliveryZone, on_delete=models.PROTECT, related_name="places")
    is_dakar = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        self.is_dakar = self.zone_id != DeliveryZone.OUTSIDE_DAKAR
        super().save(*args, **kwargs)

    @property
    def transport_fee_xof(self) -> int:
        return self.zone.fee_xof

    def __str__(self):
        return self.name


class DeliveryAttempt(AppendOnlyModel):
    """Tentative de livraison. Le nombre maximal de tentatives reste à décider (PD-14)."""

    class Outcome(models.TextChoices):
        DELIVERED = "delivered", "Livrée (en tout ou en partie)"
        REFUSED = "refused", "Refus total"
        UNREACHABLE = "unreachable", "Client absent ou injoignable"
        OTHER = "other", "Autre"

    order = models.ForeignKey(
        "orders.Order", on_delete=models.PROTECT, related_name="delivery_attempts"
    )
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    note = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome__in=["delivered", "refused", "unreachable", "other"]),
                name="delivery_attempt_outcome_valid",
            ),
        ]


class CashRemittance(TimeStampedModel):
    """Encaissement en espèces dans Dakar et remise à VISEND (DEC-28, DEC-46, DEC-47, DEC-50).

    Le délai de 24 h ouvrées de versement part de la confirmation de la remise par l'admin
    (remitted_at, DEC-46, DEC-63). Le livreur doit remettre les espèces sous 24 h (DEC-47).
    """

    order = models.OneToOneField(
        "orders.Order", on_delete=models.PROTECT, related_name="cash_remittance"
    )
    amount_collected_xof = models.PositiveBigIntegerField()
    collected_at = models.DateTimeField()
    remitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(amount_collected_xof__gt=0), name="cash_remittance_amount_positive"
            ),
            models.CheckConstraint(
                condition=Q(remitted_at__isnull=True) | Q(remitted_at__gte=F("collected_at")),
                name="cash_remittance_after_collection",
            ),
            models.CheckConstraint(
                condition=Q(remitted_at__isnull=True) | Q(confirmed_by__isnull=False),
                name="cash_remittance_confirmed_by_admin",
            ),
        ]


class MobilePayment(TimeStampedModel):
    """Paiement Wave ou Orange Money hors de Dakar (DEC-53, DEC-57 à DEC-59).

    Créé à la remise du colis, pour les seuls produits gardés. La confirmation vient du
    prestataire (webhook) ou, au lancement, de l'admin (confirmed_by). Le délai de versement
    part de confirmed_at (DEC-56). Le prestataire reste à choisir (PD-08).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "En attente"
        SUCCEEDED = "succeeded", "Reçu"
        FAILED = "failed", "Échoué"
        EXPIRED = "expired", "Expiré"

    order = models.ForeignKey(
        "orders.Order", on_delete=models.PROTECT, related_name="mobile_payments"
    )
    provider = models.CharField(max_length=32)
    provider_reference = models.CharField(max_length=128)
    amount_xof = models.PositiveBigIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending", "succeeded", "failed", "expired"]),
                name="mobile_payment_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(amount_xof__gt=0), name="mobile_payment_amount_positive"
            ),
            models.CheckConstraint(
                condition=~Q(status="succeeded") | Q(confirmed_at__isnull=False),
                name="mobile_payment_succeeded_has_date",
            ),
            models.UniqueConstraint(
                fields=["provider", "provider_reference"], name="mobile_payment_unique_ref"
            ),
            # Une commande n'est payée qu'une fois.
            models.UniqueConstraint(
                fields=["order"],
                condition=Q(status="succeeded"),
                name="mobile_payment_one_success_per_order",
            ),
        ]


class ReceivingAccounts(TimeStampedModel):
    """Numéros Wave / Orange Money de VISEND qui reçoivent les paiements hors de Dakar (DEC-96).

    Réglage modifiable par l'admin, jamais écrit dans le code. Une seule ligne (pk = 1).
    """

    wave_number = models.CharField(max_length=30, blank=True)
    orange_money_number = models.CharField(max_length=30, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="receiving_accounts_single_row"),
        ]

    @classmethod
    def current(cls) -> "ReceivingAccounts":
        return cls.objects.get_or_create(pk=1)[0]
