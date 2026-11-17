"""Grille des villes de livraison tenue par l'admin (SC-40, DEC-54). Changements journalisés."""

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
from apps.logistics.models import DeliveryCity

FIELDS = ("name", "is_dakar", "transport_fee_xof", "is_active")


class AdminCitySerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryCity
        fields = ["id", "name", "is_dakar", "transport_fee_xof", "is_active", "updated_at"]
        read_only_fields = ["id", "updated_at"]

    def validate(self, attrs):
        is_dakar = attrs.get("is_dakar", getattr(self.instance, "is_dakar", False))
        fee = attrs.get("transport_fee_xof", getattr(self.instance, "transport_fee_xof", 0))
        if is_dakar and fee:
            # DEC-50 : dans Dakar, la livraison est gratuite pour le client.
            raise serializers.ValidationError(
                {"transport_fee_xof": "Dans Dakar, la livraison est gratuite : tarif 0."}
            )
        return attrs


class AdminCityViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Les villes ne se suppriment pas (commandes passées) : on les désactive."""

    permission_classes = [IsAdminRole]
    serializer_class = AdminCitySerializer
    queryset = DeliveryCity.objects.order_by("-is_dakar", "name")
    http_method_names = ["get", "post", "patch"]

    def create(self, request, *args, **kwargs):
        try:
            return super().create(request, *args, **kwargs)
        except IntegrityError:
            return error_response(request, 400, "city_exists", "Cette ville existe déjà.")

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
