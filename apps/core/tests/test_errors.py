import pytest
from rest_framework import serializers
from rest_framework.exceptions import NotAuthenticated
from rest_framework.test import APIRequestFactory

from apps.core.exceptions import api_exception_handler


def _context():
    request = APIRequestFactory().get("/")
    request.request_id = "req-12345678"
    return {"request": request}


def test_simple_error_uses_the_standard_format():
    response = api_exception_handler(NotAuthenticated(), _context())

    assert response.status_code == 401
    assert response.data["error"]["code"] == "not_authenticated"
    assert response.data["error"]["request_id"] == "req-12345678"
    assert response.data["error"]["details"] == {}


def test_validation_error_exposes_field_details():
    exc = serializers.ValidationError({"phone": ["Format invalide."]})

    response = api_exception_handler(exc, _context())

    assert response.status_code == 400
    assert response.data["error"]["code"] == "invalid"
    assert response.data["error"]["details"] == {"phone": ["Format invalide."]}


def test_unhandled_exception_is_left_to_django():
    assert api_exception_handler(RuntimeError("boom"), _context()) is None


@pytest.mark.django_db
def test_unknown_api_route_returns_404(client):
    assert client.get("/api/v1/does-not-exist").status_code == 404
