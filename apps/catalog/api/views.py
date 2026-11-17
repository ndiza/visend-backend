"""Catalogue vendeur. Toutes les lectures passent par catalog.selectors (DEC-21, DEC-23)."""

import mimetypes
from pathlib import PurePosixPath

from django.conf import settings
from django.db.models.functions import Collate
from django.http import FileResponse, Http404, HttpResponse
from django.utils.encoding import escape_uri_path
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import filters, mixins, viewsets
from rest_framework.views import APIView

from apps.catalog.api.serializers import SellerProductSerializer
from apps.catalog.models import ProductMedia
from apps.catalog.selectors import visible_media_for, visible_products_for
from apps.core.permissions import IsSeller


@extend_schema(
    parameters=[
        OpenApiParameter("search", str, description="Recherche dans le nom et la description"),
        OpenApiParameter("available", bool, description="true : produits en stock seulement"),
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
        # Ordre alphabétique français : « Écouteurs » avant « Sac » (collation ICU de PostgreSQL).
        return queryset.prefetch_related("media").order_by(Collate("name", "fr-x-icu"), "id")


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
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if settings.DEBUG:
            return FileResponse(media.file.open("rb"), as_attachment=True, filename=filename)

        response = HttpResponse(content_type=content_type)
        response["X-Accel-Redirect"] = f"/protected-media/{escape_uri_path(media.file.name)}"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
