"""Catalogue vendeur. Toutes les lectures passent par catalog.selectors (DEC-21, DEC-23)."""

import uuid
from pathlib import PurePosixPath

from django.conf import settings
from django.db.models.functions import Collate
from django.http import FileResponse, Http404, HttpResponse
from django.utils.encoding import escape_uri_path
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import filters, mixins, serializers, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.api.serializers import CategorySerializer, SellerProductSerializer
from apps.catalog.models import Category, ProductMedia
from apps.catalog.selectors import visible_media_for, visible_products_for
from apps.core.file_signatures import content_type_for_extension
from apps.core.permissions import IsSeller


@extend_schema(
    parameters=[
        OpenApiParameter("search", str, description="Recherche dans le nom et la description"),
        OpenApiParameter("available", bool, description="true : produits en stock seulement"),
        OpenApiParameter(
            "category", str, description="Identifiant de catégorie, ou « none » pour « Autres »"
        ),
    ]
)
class SellerProductViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    serializer_class = SellerProductSerializer
    permission_classes = [IsSeller]
    lookup_field = "public_id"
    lookup_value_converter = "uuid"
    filter_backends = [filters.SearchFilter]
    search_fields = ["name", "description"]

    def get_queryset(self):
        # Le vendeur vient de la session, jamais de la requête (isolation, MISSION §8).
        queryset = visible_products_for(self.request.user.seller_profile)
        if self.request.query_params.get("available") == "true":
            queryset = queryset.filter(stock_available__gt=0)
        category = self.request.query_params.get("category")
        if category == "none":
            queryset = queryset.filter(category__isnull=True)
        elif category:
            category_id = _uuid_or_none(category)
            queryset = (
                queryset.filter(category__public_id=category_id) if category_id else queryset.none()
            )
        # Ordre alphabétique français : « Écouteurs » avant « Sac » (collation ICU de PostgreSQL).
        return (
            queryset.select_related("category")
            .prefetch_related("media")
            .order_by(Collate("name", "fr-x-icu"), "id")
        )


def _uuid_or_none(value: str):
    """Un identifiant mal formé ne doit pas provoquer d'erreur 500 : il ne trouve rien."""
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


# Produits montrés par rayon sur l'accueil ; le reste s'ouvre dans le catalogue.
SECTION_SIZE = 12


class SellerCatalogSectionsView(APIView):
    """Accueil vendeur (DEC-114) : les produits de son niveau, rangés par catégorie.

    Même filtre de visibilité que le catalogue (DEC-21, DEC-23). Rayons dans l'ordre choisi
    par l'admin, « Autres » (sans catégorie) en dernier ; rayons vides omis. Dans un rayon :
    produits disponibles d'abord, puis ordre alphabétique.
    """

    permission_classes = [IsSeller]

    @extend_schema(
        responses=inline_serializer(
            name="CatalogSection",
            many=True,
            fields={
                "category": CategorySerializer(allow_null=True),
                "count": serializers.IntegerField(),
                "products": SellerProductSerializer(many=True),
            },
        )
    )
    def get(self, request):
        visible = (
            visible_products_for(request.user.seller_profile)
            .select_related("category")
            .prefetch_related("media")
        )
        products = sorted(
            visible,
            key=lambda p: (p.stock_available == 0, p.name.casefold()),
        )
        groups: dict[int | None, list] = {}
        for product in products:
            groups.setdefault(product.category_id, []).append(product)
        order = [c for c in Category.objects.all() if c.id in groups]
        sections = [(category, groups[category.id]) for category in order]
        if None in groups:
            sections.append((None, groups[None]))
        context = {"request": request}
        return Response(
            [
                {
                    "category": CategorySerializer(category).data if category else None,
                    "count": len(items),
                    "products": SellerProductSerializer(
                        items[:SECTION_SIZE], many=True, context=context
                    ).data,
                }
                for category, items in sections
            ],
            status=status.HTTP_200_OK,
        )


class SellerMediaDownloadView(APIView):
    """Téléchargement d'un média d'un produit visible (DEC-36, abus n° 3 de BR-CAT-06).

    En production, Nginx sert le fichier après autorisation (X-Accel-Redirect, ADR-0009).
    En développement local (DEBUG), Django le sert lui-même.
    """

    permission_classes = [IsSeller]

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    def get(self, request, public_id, media_id):
        try:
            media = visible_media_for(request.user.seller_profile, public_id, media_id)
        except ProductMedia.DoesNotExist as exc:
            raise Http404 from exc

        filename = PurePosixPath(media.file.name).name
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        # Content-Type depuis la liste blanche, jamais deviné du nom stocké (un média
        # historique mal nommé n'a pas de Content-Type ici, donc pas de sniff possible).
        content_type = content_type_for_extension(extension) or "application/octet-stream"
        if settings.DEBUG:
            response = FileResponse(
                media.file.open("rb"),
                as_attachment=True,
                filename=filename,
                content_type=content_type,
            )
        else:
            response = HttpResponse(content_type=content_type)
            response["X-Accel-Redirect"] = f"/protected-media/{escape_uri_path(media.file.name)}"
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return response
