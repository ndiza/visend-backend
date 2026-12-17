from django.db import models
from django.db.models import F, Q

from apps.accounts.models import SellerProfile
from apps.core.models import TimeStampedModel


class SubscriptionPlan(models.Model):
    """Niveau d'abonnement (DEC-14, DEC-18).

    Visibilité du catalogue (DEC-136, remplace DEC-21) : un vendeur voit les produits dont la
    commission est strictement inférieure à `commission_below_xof` de son niveau ; vide = aucune
    limite. Les niveaux s'additionnent. `min_commission_xof` est le seuil affiché au public
    (« commission minimale de 5 000 F par vente ») ; il ne filtre rien.
    """

    level = models.PositiveSmallIntegerField(primary_key=True)
    label = models.CharField(max_length=64)
    price_xof = models.PositiveBigIntegerField()
    commission_below_xof = models.PositiveBigIntegerField(null=True, blank=True)
    min_commission_xof = models.PositiveBigIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["level"]
        constraints = [
            models.CheckConstraint(
                condition=Q(level__gte=1, level__lte=4), name="plan_level_1_to_4"
            ),
            models.CheckConstraint(condition=Q(price_xof__gt=0), name="plan_price_positive"),
        ]

    def __str__(self):
        return f"{self.label} ({self.price_xof} XOF)"


class Subscription(TimeStampedModel):
    """Période d'abonnement mensuel d'un vendeur.

    Fin d'abonnement (DEC-70, DEC-73) : 3 jours de grâce, puis commandes bloquées et catalogue
    du dernier niveau payé. Ces règles sont appliquées par les sélecteurs et les services.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "En attente de paiement"
        ACTIVE = "active", "Active"
        EXPIRED = "expired", "Expirée"
        CANCELLED = "cancelled", "Annulée"
        # DEC-168 (reprend DEC-130) : période payée mais absorbée par une montée de niveau
        # (effet immédiat jusqu'à la même échéance, avance comprise ; rien n'est perdu, la
        # durée et l'argent déjà payés sont repris dans la nouvelle période). Jamais réécrite.
        REPLACED = "replaced", "Remplacée"

    seller = models.ForeignKey(
        SellerProfile, on_delete=models.PROTECT, related_name="subscriptions"
    )
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT, related_name="+")
    # Prix figé au moment de la souscription : un changement de grille ne réécrit pas le passé.
    price_xof = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    # DEC-165 (1) : instant du changement de niveau qui a remplacé cette période (H-13).
    replaced_at = models.DateTimeField(null=True, blank=True)
    # B1 (relecture) : devis mémorisé au paiement en ligne (``periods.quote``), pour détecter
    # à la confirmation un changement d'état survenu entre-temps (ex. une autre montée de
    # niveau confirmée pendant que ce paiement était en attente). Vide hors paiement en ligne.
    quoted_kind = models.CharField(max_length=10, blank=True)
    quoted_current_level = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending", "active", "expired", "cancelled", "replaced"]),
                name="subscription_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(price_xof__gt=0), name="subscription_price_positive"
            ),
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=models.F("starts_at")),
                name="subscription_period_ordered",
            ),
            models.CheckConstraint(
                condition=~Q(status="replaced") | Q(replaced_at__isnull=False),
                name="subscription_replaced_has_date",
            ),
            # Un seul abonnement « actif » à la fois (restauré : la coexistence d'une période
            # en cours et d'une période payée d'avance se fait en gardant l'ancienne « active »
            # EXPIRED tant que la nouvelle n'est pas confirmée — jamais deux ACTIVE ensemble).
            models.UniqueConstraint(
                fields=["seller"],
                condition=Q(status="active"),
                name="subscription_one_active_per_seller",
            ),
        ]
        indexes = [models.Index(fields=["status", "ends_at"], name="subscription_expiry_idx")]


class SubscriptionPayment(TimeStampedModel):
    """Paiement d'une période d'abonnement via Bictorys (DEC-16), renouvelé à la main (DEC-71)."""

    class Status(models.TextChoices):
        PENDING = "pending", "En attente"
        SUCCEEDED = "succeeded", "Réussi"
        FAILED = "failed", "Échoué"

    subscription = models.ForeignKey(
        Subscription, on_delete=models.PROTECT, related_name="payments"
    )
    provider = models.CharField(max_length=32)
    provider_reference = models.CharField(max_length=128)
    amount_xof = models.PositiveBigIntegerField()
    # DEC-178 : frais MoneyFusion ajoutés au moment du paiement et total envoyé au
    # prestataire. ``amount_xof`` reste le montant dû (prix ou différence de niveau) — il sert
    # toujours au calcul de la période et au contrôle anti-fraude. ``fee_xof``/``total_xof``
    # sont ``null`` pour SasPay, Bictorys, l'activation manuelle (aucun frais), et pour tout
    # paiement MoneyFusion créé avant ce changement (comportement d'avant conservé).
    fee_xof = models.PositiveIntegerField(null=True, blank=True)
    total_xof = models.PositiveBigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending", "succeeded", "failed"]),
                name="subscription_payment_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(amount_xof__gt=0), name="subscription_payment_positive"
            ),
            # DEC-178 (relecture) : les deux sont nuls ensemble (aucun frais : SasPay,
            # Bictorys, l'admin, ou un paiement MoneyFusion créé avant ce changement), ou tous
            # les deux renseignés et cohérents (jamais l'un sans l'autre).
            models.CheckConstraint(
                condition=Q(fee_xof__isnull=True, total_xof__isnull=True)
                | Q(fee_xof__isnull=False, total_xof=F("amount_xof") + F("fee_xof")),
                name="subscription_payment_total_consistent",
            ),
            # Un webhook rejoué n'active pas deux périodes.
            models.UniqueConstraint(
                fields=["provider", "provider_reference"],
                name="subscription_payment_unique_ref",
            ),
        ]


class TrainingLink(TimeStampedModel):
    """Lien de formation ou de ressource, rattaché à un niveau (DEC-141).

    Un vendeur dont l'abonnement est actif voit les liens de son niveau et des niveaux
    inférieurs, et les ouvre d'un clic. Le lien pointe vers un contenu hébergé ailleurs.
    """

    level = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT, related_name="+")
    title = models.CharField(max_length=150)
    url = models.URLField(max_length=500)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["level", "position", "id"]

    def __str__(self):
        return self.title


class RenewalReminderEmail(TimeStampedModel):
    """Trace des e-mails de rappel d'échéance (DEC-145, DEC-149) : un seul envoi par vendeur,
    par échéance et par sorte (« soon » = 5 jours avant, « today » = le jour même)."""

    class Kind(models.TextChoices):
        SOON = "soon", "5 jours avant"
        TODAY = "today", "Le jour même"

    seller = models.ForeignKey(
        SellerProfile, on_delete=models.CASCADE, related_name="renewal_reminder_emails"
    )
    due_date = models.DateField()
    kind = models.CharField(max_length=8, choices=Kind.choices)
    sent = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["seller", "due_date", "kind"], name="renewal_reminder_email_once"
            ),
        ]
