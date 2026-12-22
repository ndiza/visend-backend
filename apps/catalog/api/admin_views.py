"""Produits et stock vus par l'admin (SC-32, SC-33). Tout changement est journalisé (DEC-97)."""

from pathlib import PurePosixPath
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, HttpResponse
from django.urls import reverse
from django.utils.encoding import escape_uri_path
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.validators import UniqueValidator
from rest_framework.views import APIView

from apps.audit.api import JournalEntrySerializer
from apps.audit.selectors import journal_for
from apps.audit.services import record
from apps.catalog.models import CatalogSettings, Category, Product, ProductMedia
from apps.core.exceptions import error_response
from apps.core.file_signatures import (
    IMAGE,
    VIDEO,
    content_type_for_extension,
    detect_kind_and_extension,
)
from apps.core.permissions import IsAdminRole, IsTeam
from apps.inventory.models import StockMovement
from apps.inventory.services import StockError, adjust_stock
from apps.subscriptions.selectors import level_for_commission

EDITABLE = (
    "name",
    "description",
    "price_xof",
    "commission_xof",
    "purchase_price_xof",
    "visible_in_trial",
    "status",
)


class AdminMediaSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    url = serializers.SerializerMethodField()
    size_bytes = serializers.SerializerMethodField()

    class Meta:
        model = ProductMedia
        fields = ["id", "kind", "url", "size_bytes", "sort_order"]

    def get_url(self, media) -> str:
        return reverse(
            "v1:admin-product-media-file",
            kwargs={"public_id": media.product.public_id, "media_id": media.public_id},
        )

    def get_size_bytes(self, media) -> int | None:
        try:
            return media.file.size
        except (FileNotFoundError, OSError, ValueError):
            return None


class AdminProductSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    media = AdminMediaSerializer(many=True, read_only=True)
    visible_from_level = serializers.SerializerMethodField(
        help_text="Plus petit niveau qui voit ce produit (seuils de commission DEC-136), ou null"
    )
    # DEC-108 : prix d'achat obligatoire à la création et à chaque modification.
    purchase_price_xof = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    # DEC-114 : identifiant de la catégorie, ou null pour « Autres ».
    category = serializers.SlugRelatedField(
        slug_field="public_id",
        queryset=Category.objects.all(),
        allow_null=True,
        required=False,
    )

    def validate(self, attrs):
        price = attrs.get("purchase_price_xof", getattr(self.instance, "purchase_price_xof", None))
        if price is None:
            raise serializers.ValidationError(
                {"purchase_price_xof": "Indiquez le prix d'achat, en F CFA."}
            )
        return attrs

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "description",
            "price_xof",
            "commission_xof",
            "purchase_price_xof",
            "visible_in_trial",
            "category",
            "stock_available",
            "status",
            "created_at",
            "updated_at",
            "media",
            "visible_from_level",
        ]
        read_only_fields = ["stock_available", "created_at", "updated_at"]
        # ADR-0005 : la base refuse un montant à 0 (product_price_positive,
        # product_commission_positive). On le refuse dès la validation (400 clair)
        # plutôt que de laisser remonter une IntegrityError (500).
        extra_kwargs = {
            "price_xof": {"min_value": 1},
            "commission_xof": {"min_value": 1},
        }

    def get_visible_from_level(self, product) -> int | None:
        """Même règle que le catalogue vendeur (DEC-136)."""
        return level_for_commission(product.commission_xof)


class StockInputSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(["entry", "correction"])
    delta = serializers.IntegerField(min_value=-100_000, max_value=100_000)
    reason = serializers.CharField(max_length=255)


class MediaInputSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(ProductMedia.Kind.choices)
    file = serializers.FileField()


class StockMovementSerializer(serializers.ModelSerializer):
    reason_label = serializers.CharField(source="get_reason_display")
    author = serializers.SerializerMethodField()
    order_id = serializers.UUIDField(source="order.public_id", allow_null=True, default=None)

    class Meta:
        model = StockMovement
        fields = ["delta", "reason", "reason_label", "note", "author", "order_id", "created_at"]

    def get_author(self, m) -> str:
        if m.author is None:
            return ""
        profile = getattr(m.author, "seller_profile", None)
        return profile.full_name if profile else m.author.username


def _changes(before: Product, after: dict) -> tuple[dict, dict]:
    old, new = {}, {}
    for field in EDITABLE:
        if field in after and getattr(before, field) != after[field]:
            old[field], new[field] = getattr(before, field), after[field]
    return old, new


@extend_schema(
    parameters=[
        OpenApiParameter("search", str, description="Nom du produit"),
        OpenApiParameter("status", str, description="draft, published, archived"),
        OpenApiParameter(
            "category", str, description="Identifiant d'une catégorie, ou « none » pour Autres"
        ),
    ]
)
class AdminProductViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsTeam]
    serializer_class = AdminProductSerializer

    def get_permissions(self):
        # DEC-156 : l'employé crée et modifie les produits, prix compris ; supprimer reste admin.
        if self.action == "destroy":
            return [IsAdminRole()]
        return super().get_permissions()

    lookup_field = "public_id"
    lookup_value_converter = "uuid"
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        queryset = (
            Product.objects.select_related("category")
            .prefetch_related("media")
            .order_by("name", "id")
        )
        params = self.request.query_params
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("search", "").strip():
            queryset = queryset.filter(Q(name__icontains=params["search"].strip()))
        category = params.get("category", "")
        if category == "none":
            queryset = queryset.filter(category__isnull=True)  # « Autres »
        elif category:
            try:
                queryset = queryset.filter(category__public_id=UUID(category))
            except ValueError:
                queryset = queryset.none()
        return queryset

    def perform_create(self, serializer):
        with transaction.atomic():
            product = serializer.save()
            record(
                self.request.user,
                "product.created",
                product,
                after={f: getattr(product, f) for f in EDITABLE},
            )

    def perform_update(self, serializer):
        with transaction.atomic():
            product = Product.objects.select_for_update().get(pk=serializer.instance.pk)
            old, new = _changes(product, serializer.validated_data)
            serializer.save()
            if new:
                # Prix et commission sont de l'argent : chaque changement est tracé (DEC-97).
                record(self.request.user, "product.updated", product, before=old, after=new)

    def destroy(self, request, *args, **kwargs):
        return error_response(
            request, 405, "not_allowed", "Un produit ne se supprime pas : archivez-le."
        )

    @extend_schema(request=StockInputSerializer, responses=AdminProductSerializer)
    @action(detail=True, methods=["post"], url_path="stock")
    def stock(self, request, public_id=None):
        """Entrée de marchandise ou correction de stock, avec motif obligatoire."""
        payload = StockInputSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            product = adjust_stock(self.get_object(), admin=request.user, **payload.validated_data)
        except StockError as exc:
            return error_response(request, 400, exc.code, exc.message, exc.details)
        return Response(AdminProductSerializer(product).data)

    @extend_schema(responses=StockMovementSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="stock-movements")
    def stock_movements(self, request, public_id=None):
        movements = (
            self.get_object()
            .stock_movements.select_related("author__seller_profile", "order")
            .order_by("-created_at", "-id")[:200]
        )
        return Response(StockMovementSerializer(movements, many=True).data)

    @extend_schema(responses=JournalEntrySerializer(many=True))
    @action(detail=True, methods=["get"])
    def journal(self, request, public_id=None):
        return Response(JournalEntrySerializer(journal_for(self.get_object()), many=True).data)

    @extend_schema(request=MediaInputSerializer, responses=AdminProductSerializer)
    @action(detail=True, methods=["post"], url_path="media")
    def add_media(self, request, public_id=None):
        """Photo (JPG, PNG, WebP, 10 Mo) ou vidéo (MP4, 100 Mo) : DEC-40."""
        product = self.get_object()
        payload = MediaInputSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        kind = payload.validated_data["kind"]
        file = payload.validated_data["file"]
        # B1 (périmètre étendu) : la signature binaire réelle doit correspondre au type
        # déclaré, jamais seulement l'extension fournie (security-architecture §6). Le fichier
        # est ensuite renommé d'après cette signature, jamais d'après son nom d'origine.
        detected_kind, detected_extension = detect_kind_and_extension(file)
        expected_kind = IMAGE if kind == ProductMedia.Kind.IMAGE else VIDEO
        if detected_kind != expected_kind:
            return error_response(
                request,
                400,
                "invalid_media",
                "Le contenu du fichier ne correspond pas au type de média choisi.",
            )
        file.name = f"media.{detected_extension}"
        media = ProductMedia(
            product=product,
            kind=kind,
            file=file,
            sort_order=product.media.count(),
        )
        try:
            media.full_clean(exclude=["public_id"])
        except DjangoValidationError as exc:
            messages = exc.message_dict.get("file") or exc.messages
            return error_response(request, 400, "invalid_media", messages[0])
        with transaction.atomic():
            media.save()
            record(request.user, "product.media_added", product, after={"kind": media.kind})
        product.refresh_from_db()
        return Response(AdminProductSerializer(product).data, status=status.HTTP_201_CREATED)


class MediaPositionSerializer(serializers.Serializer):
    position = serializers.IntegerField(min_value=0)


class AdminMediaView(APIView):
    """Un média d'un produit : affichage (y compris brouillon) et suppression, pour l'admin."""

    permission_classes = [IsTeam]

    def _media(self, public_id, media_id):
        return (
            ProductMedia.objects.select_related("product")
            .filter(product__public_id=public_id, public_id=media_id)
            .first()
        )

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    def get(self, request, public_id, media_id):
        media = self._media(public_id, media_id)
        if media is None:
            return error_response(request, 404, "not_found", "Média introuvable.")
        filename = PurePosixPath(media.file.name).name
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        # Content-Type depuis la liste blanche, jamais deviné du nom stocké (média historique
        # mal nommé : octet-stream en téléchargement forcé, jamais interprété par le
        # navigateur).
        content_type = content_type_for_extension(extension)
        disposition = "inline" if content_type else "attachment"
        content_type = content_type or "application/octet-stream"
        if settings.DEBUG:
            response = FileResponse(media.file.open("rb"), content_type=content_type)
        else:
            response = HttpResponse(content_type=content_type)
            response["X-Accel-Redirect"] = f"/protected-media/{escape_uri_path(media.file.name)}"
        response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return response

    @extend_schema(request=MediaPositionSerializer, responses=AdminProductSerializer)
    def patch(self, request, public_id, media_id):
        """Déplace un média : position 0 = photo principale (catalogue et page publique)."""
        media = self._media(public_id, media_id)
        if media is None:
            return error_response(request, 404, "not_found", "Média introuvable.")
        payload = MediaPositionSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        product = media.product
        with transaction.atomic():
            ordered = [m for m in product.media.select_for_update().order_by("sort_order", "id")]
            ordered.remove(next(m for m in ordered if m.pk == media.pk))
            position = min(payload.validated_data["position"], len(ordered))
            ordered.insert(position, media)
            for index, item in enumerate(ordered):
                if item.sort_order != index:
                    item.sort_order = index
                    item.save(update_fields=["sort_order"])
            record(request.user, "product.media_moved", product, after={"position": position})
        product.refresh_from_db()
        return Response(AdminProductSerializer(product).data)

    @extend_schema(responses=AdminProductSerializer)
    def delete(self, request, public_id, media_id):
        media = self._media(public_id, media_id)
        if media is None:
            return error_response(request, 404, "not_found", "Média introuvable.")
        product = media.product
        with transaction.atomic():
            kind = media.kind
            media.delete()
            record(request.user, "product.media_removed", product, after={"kind": kind})
        return Response(AdminProductSerializer(product).data)


class CatalogSettingsSerializer(serializers.Serializer):
    low_stock_threshold = serializers.IntegerField(min_value=0, max_value=100_000)


class AdminCatalogSettingsView(APIView):
    """Seuil de stock bas, modifiable par l'admin (DEC-107). Changement journalisé."""

    permission_classes = [IsAdminRole]

    @extend_schema(responses=CatalogSettingsSerializer)
    def get(self, request):
        return Response(CatalogSettingsSerializer(CatalogSettings.current()).data)

    @extend_schema(request=CatalogSettingsSerializer, responses=CatalogSettingsSerializer)
    def put(self, request):
        payload = CatalogSettingsSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        with transaction.atomic():
            current = CatalogSettings.objects.select_for_update().get(
                pk=CatalogSettings.current().pk
            )
            before = current.low_stock_threshold
            current.low_stock_threshold = payload.validated_data["low_stock_threshold"]
            current.save()
            if before != current.low_stock_threshold:
                record(
                    request.user,
                    "settings.catalog.updated",
                    current,
                    before={"low_stock_threshold": before},
                    after={"low_stock_threshold": current.low_stock_threshold},
                )
        return Response(CatalogSettingsSerializer(current).data)


class AdminCategorySerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    name = serializers.CharField(
        max_length=80,
        validators=[
            UniqueValidator(queryset=Category.objects.all(), message="Cette catégorie existe déjà.")
        ],
    )
    product_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Category
        fields = ["id", "name", "position", "product_count"]

    def validate_name(self, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise serializers.ValidationError("Indiquez un nom.")
        return value


class AdminCategoryViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Catégories du catalogue (DEC-114). Supprimer une catégorie ne supprime aucun produit :
    ils repassent dans « Autres ». Pas de journal : ni argent ni stock (DEC-97)."""

    permission_classes = [IsTeam]

    def get_permissions(self):
        # DEC-156 : l'employé lit les catégories (fiche produit) ; les modifier reste admin.
        if self.action != "list":
            return [IsAdminRole()]
        return super().get_permissions()

    serializer_class = AdminCategorySerializer
    lookup_field = "public_id"
    lookup_value_converter = "uuid"
    http_method_names = ["get", "post", "patch", "delete"]
    pagination_class = None

    def get_queryset(self):
        return Category.objects.annotate(product_count=Count("products")).order_by(
            "position", "name"
        )


class _OverviewProduct(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    status = serializers.CharField()
    stock_available = serializers.IntegerField()
    low_stock = serializers.BooleanField(help_text="Stock au seuil d'alerte ou en dessous")
    visible_from_level = serializers.IntegerField(allow_null=True)
    image_url = serializers.CharField(allow_null=True, help_text="Photo principale, ou null")


class _OverviewCategory(serializers.Serializer):
    category = AdminCategorySerializer(allow_null=True, help_text="null : « Autres »")
    published_count = serializers.IntegerField()
    total_count = serializers.IntegerField()
    stock_total = serializers.IntegerField(help_text="Exemplaires en stock (produits publiés)")
    products = _OverviewProduct(many=True)


class AdminCatalogOverviewView(APIView):
    """Produits par catégorie : nombre de produits publiés, et pour chaque produit son stock et
    le plus petit niveau qui le voit (DEC-136). Lecture seule."""

    permission_classes = [IsTeam]

    @extend_schema(responses=_OverviewCategory(many=True))
    def get(self, request):
        from apps.subscriptions.models import SubscriptionPlan

        threshold = CatalogSettings.current().low_stock_threshold
        plans = list(SubscriptionPlan.objects.filter(is_active=True))
        categories = list(
            Category.objects.annotate(product_count=Count("products")).order_by("position", "name")
        )
        groups: dict = {c.pk: {"category": c, "products": []} for c in categories}
        groups[None] = {"category": None, "products": []}
        products = (
            Product.objects.exclude(status=Product.Status.ARCHIVED)
            .prefetch_related("media")
            .order_by("name")
        )
        for product in products:
            image = next(
                (m for m in product.media.all() if m.kind == ProductMedia.Kind.IMAGE), None
            )
            groups[product.category_id]["products"].append(
                {
                    "id": product.public_id,
                    "name": product.name,
                    "status": product.status,
                    "stock_available": product.stock_available,
                    "low_stock": product.stock_available <= threshold,
                    "visible_from_level": level_for_commission(product.commission_xof, plans),
                    "image_url": reverse(
                        "v1:admin-product-media-file",
                        kwargs={"public_id": product.public_id, "media_id": image.public_id},
                    )
                    if image
                    else None,
                }
            )
        rows = []
        for group in list(groups.values()):
            products = group["products"]
            if group["category"] is None and not products:
                continue
            published = [p for p in products if p["status"] == Product.Status.PUBLISHED]
            rows.append(
                {
                    **group,
                    "published_count": len(published),
                    "total_count": len(products),
                    "stock_total": sum(p["stock_available"] for p in published),
                }
            )
        return Response(_OverviewCategory(rows, many=True).data)
