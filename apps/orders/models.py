from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.accounts.models import SellerProfile
from apps.catalog.models import Product
from apps.core.models import AppendOnlyModel, PublicIdModel, TimeStampedModel
from apps.logistics.models import DeliveryCity

# Code lisible au téléphone et sur l'étiquette (DEC-98) : sans 0/O ni 1/I/L.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


# DEC-185 : préfixe « AD- » (Access Digital) pour les nouvelles commandes ; les anciennes
# gardent « VS- ». La recherche accepte les deux.
ORDER_CODE_PREFIXES = ("AD", "VS")


def new_order_code() -> str:
    import secrets

    return "AD-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def strip_order_code_prefix(search: str) -> str:
    """« ad-7k2m », « VS7K2M » ou « 7k2m » → « 7K2M » (recherche par code, DEC-98)."""
    code = search.upper()
    for prefix in ORDER_CODE_PREFIXES:
        if code.startswith(prefix + "-"):
            return code[len(prefix) + 1 :]
    for prefix in ORDER_CODE_PREFIXES:
        if code.startswith(prefix):
            return code[len(prefix) :]
    return code


class Order(PublicIdModel, TimeStampedModel):
    """Commande d'un vendeur pour son client final (DEC-25, DEC-41, DEC-64 à DEC-68).

    Les informations du client final sont copiées dans la commande (instantané) : il n'existe
    pas de fichier client partagé entre vendeurs (database-design §5).
    """

    # DEC-98 : code de commande lisible par le livreur, imprimé sur l'étiquette.
    code = models.CharField(max_length=9, unique=True, default=new_order_code, editable=False)

    class Status(models.TextChoices):
        # Étapes vues par le vendeur (DEC-64). Le libellé de « delivered » dépend de la zone :
        # « en attente de remise » dans Dakar, « en attente de paiement » hors de Dakar.
        NEW = "new", "Nouvelle"
        CONFIRMED = "confirmed", "Confirmée"
        PREPARING = "preparing", "En préparation"
        SHIPPING = "shipping", "En livraison"
        # DEC-99 : produit manquant avant l'expédition, le vendeur choisit la suite.
        AWAITING_SELLER = "awaiting_seller", "Produit manquant : choix du vendeur"
        DELIVERED = "delivered", "Livrée"
        PAID = "paid", "Payée"
        COMMISSION_PAID = "commission_paid", "Commission versée"
        CANCELLED = "cancelled", "Annulée"
        DELIVERY_FAILED = "delivery_failed", "Échec de livraison"
        RETURNED = "returned", "Retournée"

    class CarrierKind(models.TextChoices):
        VISEND_COURIER = "visend_courier", "Livreur Access Digital Groupe"
        EXTERNAL_CARRIER = "external_carrier", "Transporteur extérieur"

    seller = models.ForeignKey(SellerProfile, on_delete=models.PROTECT, related_name="orders")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    # Niveau du vendeur au moment de la commande (contrôle de visibilité, DEC-21, DEC-23).
    plan_level_at_creation = models.PositiveSmallIntegerField()

    # Client final (DEC-67).
    customer_name = models.CharField(max_length=150)
    customer_phone = models.CharField(max_length=20)
    customer_phone_2 = models.CharField(max_length=20, blank=True)
    customer_address = models.CharField(max_length=255)
    # DEC-181 : facultatif.
    customer_landmark = models.CharField(max_length=255, blank=True)
    customer_comment = models.TextField(blank=True)
    preferred_delivery_slot = models.CharField(max_length=100, blank=True)

    # Livraison (DEC-134, DEC-135). Lieu et tarif de sa zone figés à la création.
    delivery_city = models.ForeignKey(DeliveryCity, on_delete=models.PROTECT, related_name="+")
    is_dakar = models.BooleanField()
    transport_fee_xof = models.PositiveBigIntegerField(default=0)
    carrier_kind = models.CharField(max_length=20, choices=CarrierKind.choices, blank=True)
    # Transporteur extérieur : liste encore à décider (PD-42).
    carrier_name = models.CharField(max_length=150, blank=True)
    # En-tête Idempotency-Key : une double soumission ne crée qu'une commande (testing-strategy §4).
    idempotency_key = models.UUIDField(null=True, blank=True, editable=False)

    # DEC-91 : en cas de livraison partielle, les produits refusés ne reviennent en stock
    # qu'une fois revenus au dépôt, confirmé par l'admin à cette date.
    refused_returned_at = models.DateTimeField(null=True, blank=True)
    # DEC-110 : le vendeur a coché « J'ai appelé le client, il confirme » à la saisie.
    client_confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    status__in=[
                        "new",
                        "confirmed",
                        "preparing",
                        "shipping",
                        "awaiting_seller",
                        "delivered",
                        "paid",
                        "commission_paid",
                        "cancelled",
                        "delivery_failed",
                        "returned",
                    ]
                ),
                name="order_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(plan_level_at_creation__gte=1, plan_level_at_creation__lte=4),
                name="order_plan_level_1_to_4",
            ),
            models.CheckConstraint(
                condition=Q(carrier_kind__in=["", "visend_courier", "external_carrier"]),
                name="order_carrier_kind_valid",
            ),
            models.UniqueConstraint(
                fields=["seller", "idempotency_key"],
                condition=Q(idempotency_key__isnull=False),
                name="order_unique_idempotency_key_per_seller",
            ),
        ]
        indexes = [
            models.Index(fields=["seller", "-created_at"], name="order_seller_recent_idx"),
            models.Index(fields=["status", "created_at"], name="order_status_queue_idx"),
        ]

    @property
    def is_partially_delivered(self) -> bool:
        """Mention « 1 produit sur 2 livré » : une mention, pas une étape (DEC-64)."""
        items = list(self.items.all())
        recorded = [item for item in items if item.quantity_kept is not None]
        return bool(recorded) and any(
            item.quantity_kept < item.effective_quantity for item in recorded
        )

    @property
    def refused_return_pending(self) -> bool:
        """Produits refusés lors d'une livraison partielle, pas encore revenus au dépôt."""
        return self.refused_returned_at is None and self.is_partially_delivered


class OrderItem(models.Model):
    """Ligne de commande. Prix et commission figés à la création (BR-ORD-09).

    quantity_kept est renseigné à la remise : le client ne paie que ce qu'il garde, et la
    commission se calcule par exemplaire gardé (DEC-43, DEC-45, DEC-57).
    """

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    unit_price_xof = models.PositiveBigIntegerField()
    unit_commission_xof = models.PositiveBigIntegerField()
    # DEC-106 : prix d'achat figé à la commande, comme le prix et la commission. Vide si le
    # produit n'en avait pas : la marge de cette ligne est alors inconnue (jamais devinée).
    unit_purchase_price_xof = models.PositiveBigIntegerField(null=True, blank=True)
    quantity_kept = models.PositiveIntegerField(null=True, blank=True)
    # DEC-126 : exemplaires gardés puis rendus par le client après paiement (revenus au dépôt).
    quantity_returned = models.PositiveIntegerField(default=0)
    # DEC-99 : exemplaires introuvables avant l'expédition. Ils ne sont ni livrés, ni
    # facturés, ni remis en stock (ils n'existent pas).
    quantity_missing = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            # DEC-126 : on ne rend pas plus que ce que le client a gardé.
            models.CheckConstraint(
                condition=Q(quantity_returned=0) | Q(quantity_returned__lte=F("quantity_kept")),
                name="item_returned_not_above_kept",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="order_item_quantity_positive"
            ),
            models.CheckConstraint(
                condition=Q(quantity_missing__lte=F("quantity")),
                name="order_item_missing_within_quantity",
            ),
            models.CheckConstraint(
                condition=Q(unit_price_xof__gt=0, unit_commission_xof__gt=0),
                name="order_item_amounts_positive",
            ),
            models.CheckConstraint(
                condition=Q(quantity_kept__isnull=True)
                | Q(quantity_kept__lte=F("quantity") - F("quantity_missing")),
                name="order_item_kept_not_above_ordered",
            ),
            models.UniqueConstraint(
                fields=["order", "product"], name="order_item_one_line_per_product"
            ),
        ]

    def __str__(self):
        return f"{self.quantity} × {self.product_id}"

    @property
    def effective_quantity(self) -> int:
        """Quantité réellement à livrer : commandée moins manquante (DEC-99)."""
        return self.quantity - self.quantity_missing

    @property
    def commission_due_xof(self) -> int:
        """Commission par exemplaire gardé (DEC-45). Zéro tant que la remise n'est pas saisie."""
        return self.unit_commission_xof * (self.quantity_kept or 0)


class OrderStatusEvent(AppendOnlyModel):
    """Historique des changements d'étape, en ajout seul (DEC-64)."""

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="status_events")
    from_status = models.CharField(max_length=16, blank=True)
    to_status = models.CharField(max_length=16)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )


class Dispute(PublicIdModel, TimeStampedModel):
    """Litige ouvert par le vendeur sur une de ses commandes (DEC-122).

    Aucun effet sur l'argent : l'admin répond et clôt (résolu ou refusé). Une seule demande
    ouverte à la fois par commande.
    """

    class Reason(models.TextChoices):
        NOT_DELIVERED = "not_delivered", "Colis non livré"
        DAMAGED = "damaged", "Produit abîmé ou défectueux"
        WRONG_ITEM = "wrong_item", "Mauvais produit livré"
        COMMISSION = "commission", "Problème de commission"
        OTHER = "other", "Autre"

    class Status(models.TextChoices):
        OPEN = "open", "En cours"
        RESOLVED = "resolved", "Résolu"
        REJECTED = "rejected", "Refusé"

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="disputes")
    seller = models.ForeignKey(SellerProfile, on_delete=models.PROTECT, related_name="disputes")
    reason = models.CharField(max_length=24, choices=Reason.choices)
    message = models.TextField(max_length=1000)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    admin_response = models.TextField(max_length=1000, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["open", "resolved", "rejected"]),
                name="dispute_status_valid",
            ),
            models.UniqueConstraint(
                fields=["order"], condition=Q(status="open"), name="dispute_one_open_per_order"
            ),
            models.CheckConstraint(
                condition=Q(status="open") | Q(closed_at__isnull=False),
                name="dispute_closed_has_date",
            ),
        ]
