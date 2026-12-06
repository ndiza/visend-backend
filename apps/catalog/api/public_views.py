"""Page publique (SC-01, DEC-79, DEC-81) : niveaux, prix et aperçu de quelques produits.

Sans connexion. Pour chaque produit coché par l'admin : photo, nom, commission et niveau
requis. Jamais de stock, de prix de vente, de prix d'achat ni de lien de téléchargement.
"""

from pathlib import PurePosixPath

from django.conf import settings
from django.http import FileResponse, HttpResponse
from django.urls import reverse
from django.utils.encoding import escape_uri_path
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import ProductMedia
from apps.catalog.selectors import public_preview_products
from apps.core.exceptions import error_response
from apps.core.file_signatures import content_type_for_extension
from apps.subscriptions.models import SubscriptionPlan
from apps.subscriptions.selectors import level_for_commission

PREVIEW_MAX = 6  # « environ 6 » (DEC-81) : au-delà, les commissions les plus basses d'abord


class _Plan(serializers.Serializer):
    level = serializers.IntegerField()
    price_xof = serializers.IntegerField()
    min_commission_xof = serializers.IntegerField(
        allow_null=True, help_text="DEC-136 : seuil affiché au public ; null au niveau 4"
    )


class _PreviewProduct(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    commission_xof = serializers.IntegerField()
    required_level = serializers.IntegerField()
    image_url = serializers.CharField(allow_null=True)


class PublicHomeSerializer(serializers.Serializer):
    plans = _Plan(many=True)
    products = _PreviewProduct(many=True)


def _first_image(product) -> ProductMedia | None:
    return product.media.filter(kind=ProductMedia.Kind.IMAGE).order_by("sort_order", "id").first()


class PublicHomeView(APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(responses=PublicHomeSerializer)
    def get(self, request):
        plans = list(SubscriptionPlan.objects.filter(is_active=True).order_by("level"))
        products = []
        for product in public_preview_products():
            # DEC-136 : plus petit niveau qui voit cette commission.
            level = level_for_commission(product.commission_xof, plans)
            if level is None:
                continue
            image = _first_image(product)
            products.append(
                {
                    "id": product.public_id,
                    "name": product.name,
                    "commission_xof": product.commission_xof,
                    "required_level": level,
                    "image_url": reverse(
                        "v1:public-product-image", kwargs={"public_id": product.public_id}
                    )
                    if image
                    else None,
                }
            )
            if len(products) == PREVIEW_MAX:
                break
        return Response(
            PublicHomeSerializer(
                {
                    "plans": [
                        {
                            "level": p.level,
                            "price_xof": p.price_xof,
                            "min_commission_xof": p.min_commission_xof,
                        }
                        for p in plans
                    ],
                    "products": products,
                }
            ).data
        )


class PublicProductImageView(APIView):
    """Première photo d'un produit de l'aperçu, affichée dans la page (pas de téléchargement)."""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(responses={(200, "image/*"): bytes})
    def get(self, request, public_id):
        product = public_preview_products().filter(public_id=public_id).first()
        image = _first_image(product) if product else None
        if image is None:
            return error_response(request, 404, "not_found", "Image introuvable.")
        filename = PurePosixPath(image.file.name).name
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        # Content-Type depuis la liste blanche, jamais deviné du nom stocké (média historique
        # mal nommé : octet-stream en téléchargement forcé, jamais interprété par le
        # navigateur).
        content_type = content_type_for_extension(extension)
        # Hors liste blanche (média historique mal nommé) : téléchargement forcé, jamais
        # affiché par le navigateur. Dans la liste : affiché dans la page, sans nom de
        # fichier (pas de téléchargement, comme avant le correctif).
        disposition = "inline" if content_type else f'attachment; filename="{filename}"'
        content_type = content_type or "application/octet-stream"
        if settings.DEBUG:
            response = FileResponse(image.file.open("rb"), content_type=content_type)
        else:
            response = HttpResponse(content_type=content_type)
            response["X-Accel-Redirect"] = f"/protected-media/{escape_uri_path(image.file.name)}"
        response["Content-Disposition"] = disposition
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox; default-src 'none'"
        response["Cache-Control"] = "public, max-age=300"
        return response
