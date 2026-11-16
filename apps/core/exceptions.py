"""Format d'erreur unique de l'API (docs/api/api-standards.md §6)."""

from typing import Any

from rest_framework.response import Response
from rest_framework.views import exception_handler


def api_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    response = exception_handler(exc, context)
    if response is None:
        return None  # Erreur non gérée : Django renvoie un 500 générique, sans détail technique.

    request = context.get("request")
    code = getattr(exc, "default_code", "error")
    detail = response.data
    if isinstance(detail, dict) and "detail" in detail and len(detail) == 1:
        message, details = str(detail["detail"]), {}
    else:
        message, details = "Requête invalide.", detail

    response.data = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": getattr(request, "request_id", None),
        }
    }
    return response


def error_response(request, status: int, code: str, message: str, details=None) -> Response:
    """Réponse d'erreur métier au format standard (api-standards §6), avec ses détails."""
    return Response(
        {
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
                "request_id": getattr(request, "request_id", None),
            }
        },
        status=status,
    )
