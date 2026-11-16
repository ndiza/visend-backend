import pytest
from django.contrib.auth import get_user_model


def test_project_uses_the_custom_user_model():
    assert get_user_model()._meta.label == "accounts.User"


@pytest.mark.django_db
def test_created_user_is_never_staff_or_superuser_by_default():
    user = get_user_model().objects.create_user(username="vendeur", password="Mot-de-passe-1")

    assert not user.is_staff
    assert not user.is_superuser


@pytest.mark.django_db
def test_password_is_hashed():
    user = get_user_model().objects.create_user(username="vendeur", password="Mot-de-passe-1")

    assert user.password != "Mot-de-passe-1"
    assert user.check_password("Mot-de-passe-1")
