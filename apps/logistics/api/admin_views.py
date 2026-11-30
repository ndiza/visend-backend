"""Quartiers, villes et tarifs de livraison tenus par l'admin (SC-40, DEC-134, DEC-135).

Changements journalisés. Un tarif ne s'applique qu'aux nouvelles commandes.
"""

from django.db import IntegrityError, transaction
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.api import JournalEntrySerializer
from apps.audit.selectors import journal_for
from apps.audit.services import record
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole
from apps.logistics.models import DeliveryCity, DeliveryZone

FIELDS = ("name", "zone_id", "is_active")


class AdminCitySerializer(serializers.ModelSerializer):
    zone = serializers.PrimaryKeyRelatedField(
        queryset=DeliveryZone.objects.all(), help_text="1 à 5 : quartier de Dakar ; 0 : hors Dakar"
    )
    transport_fee_xof = serializers.IntegerField(source="zone.fee_xof", read_only=True)

    class Meta:
        model = DeliveryCity
        fields = ["id", "name", "zone", "is_dakar", "transport_fee_xof", "is_active", "updated_at"]
        read_only_fields = ["id", "is_dakar", "updated_at"]


class AdminZoneSerializer(serializers.ModelSerializer):
    label = serializers.CharField(read_only=True)
    is_dakar = serializers.BooleanField(read_only=True)
    fee_xof = serializers.IntegerField(min_value=1, max_value=1_000_000)

    class Meta:
        model = DeliveryZone
        fields = ["number", "label", "is_dakar", "fee_xof", "updated_at"]
        read_only_fields = ["number", "updated_at"]


class AdminZoneViewSet(mixins.ListModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """Tarifs des 5 zones de Dakar et du forfait hors de Dakar (DEC-134, DEC-135)."""

    permission_classes = [IsAdminRole]
    serializer_class = AdminZoneSerializer
    queryset = DeliveryZone.objects.order_by("number")
    pagination_class = None
    http_method_names = ["get", "patch"]

    def perform_update(self, serializer):
        with transaction.atomic():
            zone = DeliveryZone.objects.select_for_update().get(pk=serializer.instance.pk)
            before = zone.fee_xof
            zone = serializer.save()
            if before != zone.fee_xof:
                record(
                    self.request.user,
                    "zone.updated",
                    zone,
                    before={"fee_xof": before},
                    after={"fee_xof": zone.fee_xof},
                )


class AdminCityViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Les villes ne se suppriment pas (commandes passées) : on les désactive."""

    permission_classes = [IsAdminRole]
    serializer_class = AdminCitySerializer
    queryset = DeliveryCity.objects.select_related("zone").order_by("-is_dakar", "zone", "name")
    http_method_names = ["get", "post", "patch"]

    def create(self, request, *args, **kwargs):
        try:
            return super().create(request, *args, **kwargs)
        except IntegrityError:
            return error_response(request, 400, "city_exists", "Ce lieu existe déjà.")

    def perform_create(self, serializer):
        with transaction.atomic():
            city = serializer.save()
            record(
                self.request.user,
                "city.created",
                city,
                after={f: getattr(city, f) for f in FIELDS},
            )

    def perform_update(self, serializer):
        with transaction.atomic():
            city = DeliveryCity.objects.select_for_update().get(pk=serializer.instance.pk)
            before = {f: getattr(city, f) for f in FIELDS}
            city = serializer.save()
            after = {f: getattr(city, f) for f in FIELDS}
            changed = {f for f in FIELDS if before[f] != after[f]}
            if changed:
                # Un tarif ne s'applique qu'aux nouvelles commandes : il est figé à la création.
                record(
                    self.request.user,
                    "city.updated",
                    city,
                    before={f: before[f] for f in changed},
                    after={f: after[f] for f in changed},
                )

    @extend_schema(responses=JournalEntrySerializer(many=True))
    @action(detail=True, methods=["get"])
    def journal(self, request, pk=None):
        return Response(JournalEntrySerializer(journal_for(self.get_object()), many=True).data)
