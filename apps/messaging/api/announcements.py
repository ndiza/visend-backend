"""« Communiqués ADG » (DEC-150) : écrits par l'admin, lus par les vendeurs.

Ni argent ni stock : pas de journal (DEC-97). Texte brut, jamais interprété comme du HTML.
"""

from rest_framework import generics, mixins, serializers, viewsets

from apps.core.permissions import IsAdminRole, IsSeller
from apps.messaging.models import Announcement

SELLER_LIMIT = 10  # derniers communiqués affichés au vendeur


class AdminAnnouncementSerializer(serializers.ModelSerializer):
    title = serializers.CharField(max_length=120, trim_whitespace=True)
    body = serializers.CharField(max_length=2000, trim_whitespace=True)

    class Meta:
        model = Announcement
        fields = ["id", "title", "body", "is_active", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]


class AdminAnnouncementViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAdminRole]
    serializer_class = AdminAnnouncementSerializer
    queryset = Announcement.objects.all()
    pagination_class = None
    http_method_names = ["get", "post", "patch", "delete"]


class SellerAnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Announcement
        fields = ["id", "title", "body", "created_at"]


class SellerAnnouncementsView(generics.ListAPIView):
    """Les derniers communiqués en ligne, du plus récent au plus ancien, pour tout vendeur."""

    permission_classes = [IsSeller]
    serializer_class = SellerAnnouncementSerializer
    pagination_class = None

    def get_queryset(self):
        return Announcement.objects.filter(is_active=True)[:SELLER_LIMIT]
