import uuid

from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models import Q

from apps.core.models import PublicIdModel, TimeStampedModel


class Category(PublicIdModel, TimeStampedModel):
    """Catégorie du catalogue (DEC-114), créée et nommée par l'admin.

    Un produit sans catégorie est rangé dans « Autres » à l'affichage. Supprimer une
    catégorie ne supprime aucun produit : ils repassent simplement sans catégorie.
    """

    name = models.CharField(max_length=80, unique=True)
    # Ordre d'affichage des rayons, du plus petit au plus grand.
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self):
        return self.name


class Product(PublicIdModel, TimeStampedModel):
    """Produit du catalogue, créé par l'admin (DEC-19, DEC-36).

    Les offres groupées sont des produits normaux (« Pack 2 montres ») avec leur propre prix
    et leur propre commission (DEC-44). La visibilité par niveau (DEC-21, DEC-23) passe
    exclusivement par catalog.selectors.

    Non implémenté, en attente de décision : commission strictement inférieure au prix
    (BR-CAT-13, proposition).
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Brouillon"
        PUBLISHED = "published", "Publié"
        ARCHIVED = "archived", "Archivé"

    name = models.CharField(max_length=200)
    description = models.TextField()
    price_xof = models.PositiveBigIntegerField()
    commission_xof = models.PositiveBigIntegerField()
    # DEC-106 : prix d'achat, connu de l'admin seulement (jamais exposé aux vendeurs).
    # Vide tant qu'il n'est pas saisi : la marge affiche alors « prix d'achat manquant ».
    purchase_price_xof = models.PositiveBigIntegerField(null=True, blank=True)
    # DEC-164 : champ conservé pour compatibilité des migrations, plus lu par aucune route
    # (la page publique n'affiche plus de produits). Suppression prévue dans une version
    # suivante.
    in_public_preview = models.BooleanField(default=False)
    # DEC-137 : l'admin coche les produits qu'un vendeur en essai gratuit peut voir et vendre.
    visible_in_trial = models.BooleanField(default=False)
    # DEC-114 : rayon du catalogue. Facultatif : sans catégorie, le produit va dans « Autres ».
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="products"
    )
    # Stock disponible, c'est-à-dire non réservé (DEC-66). Modifié uniquement par
    # inventory.services, qui écrit aussi un mouvement de stock.
    stock_available = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["draft", "published", "archived"]),
                name="product_status_valid",
            ),
            # ADR-0005 : pas de montant nul là où il n'a pas de sens.
            models.CheckConstraint(condition=Q(price_xof__gt=0), name="product_price_positive"),
            models.CheckConstraint(
                condition=Q(commission_xof__gt=0), name="product_commission_positive"
            ),
        ]
        indexes = [
            # Filtre de visibilité du catalogue vendeur (requête la plus fréquente).
            models.Index(fields=["status", "commission_xof"], name="product_visibility_idx"),
        ]

    def __str__(self):
        return self.name


# DEC-40 : formats et tailles maximales des médias.
VIDEO_EXTENSIONS = ["mp4"]
IMAGE_EXTENSIONS = ["jpg", "jpeg", "png", "webp"]
MAX_VIDEO_BYTES = 100 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def _media_path(instance, filename):
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"products/{uuid.uuid4().hex}.{extension}"


class ProductMedia(PublicIdModel, TimeStampedModel):
    """Image ou vidéo marketing d'un produit (DEC-36, DEC-40, ADR-0009).

    L'accès vendeur passe par l'API, qui contrôle la visibilité. Le type réel du fichier
    (pas seulement l'extension) est vérifié au téléversement (security-architecture §6).
    """

    class Kind(models.TextChoices):
        IMAGE = "image", "Image"
        VIDEO = "video", "Vidéo"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="media")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    file = models.FileField(
        upload_to=_media_path,
        validators=[FileExtensionValidator(VIDEO_EXTENSIONS + IMAGE_EXTENSIONS)],
    )
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["product", "sort_order", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["image", "video"]), name="product_media_kind_valid"
            ),
        ]

    def clean(self):
        super().clean()
        if not self.file:
            return
        extension = self.file.name.rsplit(".", 1)[-1].lower()
        allowed, max_bytes = (
            (VIDEO_EXTENSIONS, MAX_VIDEO_BYTES)
            if self.kind == self.Kind.VIDEO
            else (IMAGE_EXTENSIONS, MAX_IMAGE_BYTES)
        )
        if extension not in allowed:
            raise ValidationError({"file": f"Format refusé pour ce type de média : .{extension}"})
        if self.file.size > max_bytes:
            raise ValidationError(
                {"file": f"Fichier trop lourd (maximum {max_bytes // 2**20} Mo)."}
            )


class CatalogSettings(TimeStampedModel):
    """Réglages du catalogue modifiables par l'admin (DEC-107). Une seule ligne (pk = 1)."""

    low_stock_threshold = models.PositiveIntegerField(default=5)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="catalog_settings_single_row"),
        ]

    @classmethod
    def current(cls) -> "CatalogSettings":
        return cls.objects.get_or_create(pk=1)[0]
