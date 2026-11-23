"""Lectures du catalogue côté vendeur : point de passage UNIQUE de la règle de visibilité.

DEC-21, DEC-23 : un vendeur ne voit et ne commande que les produits publiés dont la commission
est inférieure ou égale au prix de son niveau. Toute lecture vendeur (liste, détail, recherche,
médias) et toute création de commande passent par visible_products_for(). Ne jamais interroger
Product.objects directement depuis une vue vendeur (backend-architecture §4).
"""

from datetime import datetime
from uuid import UUID

from django.db.models import QuerySet

from apps.accounts.models import SellerProfile
from apps.catalog.models import Product, ProductMedia
from apps.subscriptions.selectors import catalog_access_for


def visible_products_for(seller: SellerProfile, now: datetime | None = None) -> QuerySet[Product]:
    access = catalog_access_for(seller, now)
    if access.visibility_threshold_xof is None:
        return Product.objects.none()
    products = Product.objects.filter(status=Product.Status.PUBLISHED)
    if access.unlimited:  # DEC-121 : niveau le plus haut, commission sans plafond
        return products
    return products.filter(commission_xof__lte=access.visibility_threshold_xof)


def visible_media_for(
    seller: SellerProfile, product_public_id: UUID, media_public_id: UUID
) -> ProductMedia:
    """Média d'un produit visible. Lève ProductMedia.DoesNotExist sinon (réponse 404)."""
    return ProductMedia.objects.select_related("product").get(
        public_id=media_public_id,
        product__public_id=product_public_id,
        product__in=visible_products_for(seller),
    )


def public_preview_products():
    """DEC-81 : produits publiés que l'admin a cochés pour la page publique."""
    from apps.catalog.models import Product

    return Product.objects.filter(status=Product.Status.PUBLISHED, in_public_preview=True).order_by(
        "commission_xof", "name"
    )
