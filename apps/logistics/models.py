from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.models import AppendOnlyModel, TimeStampedModel


class DeliveryCity(TimeStampedModel):
    """Grille des villes de livraison, tenue par l'admin (DEC-54).

    Dans Dakar, la livraison est gratuite pour le client, à la charge de VISEND (DEC-50).
    Hors de Dakar, le client paie le transport de sa ville (DEC-35, DEC-54).
    """

    name = models.CharField(max_length=100, unique=True)
    is_dakar = models.BooleanField(default=False)
    transport_fee_xof = models.PositiveBigIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(is_dakar=False) | Q(transport_fee_xof=0),
                name="delivery_city_dakar_is_free",
            ),
        ]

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
