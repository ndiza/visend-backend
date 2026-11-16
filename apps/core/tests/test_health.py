from unittest import mock

import pytest
from django.db.utils import OperationalError


@pytest.mark.django_db
def test_healthz_returns_ok_when_database_is_reachable(client):
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_healthz_returns_503_when_database_is_unreachable(client):
    with mock.patch(
        "apps.core.views.connection.ensure_connection", side_effect=OperationalError("down")
    ):
        response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json()["status"] == "error"


@pytest.mark.django_db
def test_healthz_rejects_post(client):
    assert client.post("/healthz").status_code == 405


@pytest.mark.django_db
def test_every_response_carries_a_request_id(client):
    response = client.get("/healthz")

    assert len(response["X-Request-ID"]) >= 8


@pytest.mark.django_db
def test_valid_incoming_request_id_is_propagated(client):
    response = client.get("/healthz", HTTP_X_REQUEST_ID="abcdef12-3456")

    assert response["X-Request-ID"] == "abcdef12-3456"


@pytest.mark.django_db
def test_malformed_incoming_request_id_is_replaced(client):
    response = client.get("/healthz", HTTP_X_REQUEST_ID="<script>")

    assert response["X-Request-ID"] != "<script>"
