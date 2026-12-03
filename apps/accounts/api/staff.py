"""Employés (DEC-156) : l'admin les ajoute, les désactive et leur renvoie le lien d'accès.

Un employé se connecte comme tout le monde (e-mail et mot de passe) ; il ne s'inscrit jamais.
"""

from django.contrib.auth import get_user_model
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.services import (
    AccountError,
    create_staff,
    send_staff_invitation,
    set_staff_active,
)
from apps.core.exceptions import error_response
from apps.core.permissions import IsAdminRole


class StaffSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    full_name = serializers.CharField(source="first_name", read_only=True)
    # Pas encore de mot de passe choisi : l'invitation n'a pas été utilisée.
    invitation_pending = serializers.SerializerMethodField()

    class Meta:
        model = get_user_model()
        fields = [
            "id",
            "full_name",
            "email",
            "is_active",
            "invitation_pending",
            "date_joined",
            "last_login",
        ]

    def get_invitation_pending(self, user) -> bool:
        return not user.has_usable_password()


class StaffCreateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150, trim_whitespace=True)
    email = serializers.EmailField(max_length=254)


class StaffActiveSerializer(serializers.Serializer):
    is_active = serializers.BooleanField()


class AdminStaffViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsAdminRole]
    serializer_class = StaffSerializer
    lookup_field = "public_id"
    lookup_value_converter = "uuid"
    pagination_class = None

    def get_queryset(self):
        return get_user_model().objects.filter(role="staff").order_by("-is_active", "first_name")

    @extend_schema(request=StaffCreateSerializer, responses={201: StaffSerializer})
    def create(self, request):
        payload = StaffCreateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            user = create_staff(admin=request.user, **payload.validated_data)
        except AccountError as exc:
            return error_response(request, 400, exc.code, exc.message)
        sent = send_staff_invitation(user)
        data = {**StaffSerializer(user).data, "email_sent": sent}
        return Response(data, status=status.HTTP_201_CREATED)

    @extend_schema(request=StaffActiveSerializer, responses=StaffSerializer)
    @action(detail=True, methods=["post"])
    def active(self, request, public_id=None):
        payload = StaffActiveSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        user = set_staff_active(
            admin=request.user,
            user=self.get_object(),
            active=payload.validated_data["is_active"],
        )
        return Response(StaffSerializer(user).data)

    @extend_schema(request=None, responses={200: None})
    @action(detail=True, methods=["post"])
    def invitation(self, request, public_id=None):
        user = self.get_object()
        if not user.is_active:
            return error_response(request, 400, "inactive", "Réactivez d'abord cet employé.")
        return Response({"email_sent": send_staff_invitation(user)})
