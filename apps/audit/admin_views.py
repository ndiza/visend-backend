"""Journal global (SC-41, DEC-97) : toutes les actions, filtrables, en lecture seule."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.views import APIView

from apps.audit.api import JournalEntrySerializer
from apps.audit.selectors import CATEGORIES, describe, global_journal
from apps.core.pagination import StandardPagination
from apps.core.permissions import IsAdminRole


class GlobalJournalEntrySerializer(JournalEntrySerializer):
    object = serializers.CharField()
    link = serializers.CharField()


class AdminJournalView(APIView):
    permission_classes = [IsAdminRole]

    @extend_schema(
        parameters=[
            OpenApiParameter("category", str, enum=sorted(CATEGORIES), description="Catégorie"),
            OpenApiParameter("actor", str, description="Identifiant de l'auteur"),
            OpenApiParameter("page", int),
        ],
        responses=GlobalJournalEntrySerializer(many=True),
    )
    def get(self, request):
        events = global_journal(
            category=request.query_params.get("category", ""),
            actor=request.query_params.get("actor", "").strip(),
        )
        paginator = StandardPagination()
        page = paginator.paginate_queryset(events, request, view=self)
        return paginator.get_paginated_response(
            GlobalJournalEntrySerializer(describe(page), many=True).data
        )
