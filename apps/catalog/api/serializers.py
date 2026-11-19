from django.urls import reverse
from rest_framework import serializers

from apps.catalog.models import Category, Product, ProductMedia


class SellerMediaSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    download_url = serializers.SerializerMethodField()
    size_bytes = serializers.SerializerMethodField(
        help_text="Taille du fichier, affichée avant un téléchargement (vidéos jusqu'à 100 Mo)"
    )

    class Meta:
        model = ProductMedia
        fields = ["id", "kind", "download_url", "size_bytes"]

    def get_size_bytes(self, media) -> int | None:
        try:
            return media.file.size
        except (FileNotFoundError, OSError, ValueError):
            return None  # fichier absent du stockage : l'écran n'affiche pas de taille

    def get_download_url(self, media) -> str:
        return reverse(
            "v1:seller-product-media-download",
            kwargs={"public_id": media.product.public_id, "media_id": media.public_id},
        )


class CategorySerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)

    class Meta:
        model = Category
        fields = ["id", "name"]


class SellerProductSerializer(serializers.ModelSerializer):
    """Produit vu par un vendeur : prix, commission et stock exact (DEC-20, DEC-66, DEC-77)."""

    id = serializers.UUIDField(source="public_id", read_only=True)
    is_available = serializers.SerializerMethodField()
    media = SellerMediaSerializer(many=True, read_only=True)
    # DEC-114 : null = rangé dans « Autres ».
    category = CategorySerializer(read_only=True, allow_null=True)

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "category",
            "description",
            "price_xof",
            "commission_xof",
            "stock_available",
            "is_available",
            "media",
        ]

    def get_is_available(self, product) -> bool:
        """DEC-77 : un produit en rupture reste listé, marqué indisponible."""
        return product.stock_available > 0
