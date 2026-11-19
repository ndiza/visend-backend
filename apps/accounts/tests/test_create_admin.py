from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db


def _run(username):
    out = StringIO()
    call_command("create_admin", username, email=f"{username}@example.com", stdout=out)
    return out.getvalue()


def test_creates_an_admin_who_can_use_the_admin_api():
    output = _run("fondateur")
    password = output.split(" : ")[-1].strip()

    user = get_user_model().objects.get(username="fondateur")
    assert user.role == "admin"
    assert not user.is_staff and not user.is_superuser
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login",
        {"email": "fondateur@example.com", "password": password},
        format="json",
    )
    assert login.status_code == 200
    assert client.get("/api/v1/admin/sellers").status_code == 200


def test_the_password_is_random_and_long():
    first = _run("admin-a").split(" : ")[-1].strip()
    second = _run("admin-b").split(" : ")[-1].strip()

    assert first != second
    assert len(first) >= 20


def test_refuses_an_existing_account_without_touching_it(seller):
    with pytest.raises(CommandError, match="existe déjà"):
        _run(seller.user.username)

    seller.user.refresh_from_db()
    assert seller.user.role == "seller"


def test_refuses_a_digits_only_username():
    with pytest.raises(CommandError, match="au moins une lettre"):
        _run("770000001")
