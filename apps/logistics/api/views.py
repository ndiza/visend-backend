from rest_framework import generics, serializers

from apps.core.permissions import IsSeller
from apps.logistics.models import DeliveryCity


class DeliveryCitySerializer(serializers.ModelSerializer):
    zone = serializers.IntegerField(source="zone_id", help_text="1 à 5 : Dakar ; 0 : hors de Dakar")
    transport_fee_xof = serializers.IntegerField(
        source="zone.fee_xof", help_text="Tarif payé par le client en plus des produits"
    )

    class Meta:
        model = DeliveryCity
        fields = ["id", "name", "is_dakar", "zone", "transport_fee_xof"]


class SellerDeliveryCityListView(generics.ListAPIView):
    """Quartiers de Dakar et villes, pour le formulaire de commande (DEC-134, DEC-135)."""

    permission_classes = [IsSeller]
    serializer_class = DeliveryCitySerializer
    pagination_class = None
    queryset = (
        DeliveryCity.objects.select_related("zone")
        .filter(is_active=True)
        .order_by("-is_dakar", "name")
    )
