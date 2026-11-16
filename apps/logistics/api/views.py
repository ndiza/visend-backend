from rest_framework import generics, serializers

from apps.core.permissions import IsSeller
from apps.logistics.models import DeliveryCity


class DeliveryCitySerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryCity
        fields = ["id", "name", "is_dakar", "transport_fee_xof"]


class SellerDeliveryCityListView(generics.ListAPIView):
    """Villes de la grille, pour le formulaire de commande (DEC-50, DEC-54, DEC-55)."""

    permission_classes = [IsSeller]
    serializer_class = DeliveryCitySerializer
    pagination_class = None
    queryset = DeliveryCity.objects.filter(is_active=True).order_by("-is_dakar", "name")
