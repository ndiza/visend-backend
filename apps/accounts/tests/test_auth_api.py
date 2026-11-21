"""Inscription, connexion par e-mail, confirmation, mot de passe oublié, compte de versement
(DEC-116, qui remplace en partie DEC-75 et DEC-87 ; ADR-0006)."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from apps.accounts.models import SellerProfile

PASSWORD = "Un-mot-de-passe-solide-2026"
SIGNUP = {
    "full_name": "Awa Diop",
    "email": "Awa.Diop@Example.com",
    "phone": "77 000 00 01",
    "password": PASSWORD,
    "password_confirm": PASSWORD,
    "accept_terms": True,
}


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield


@pytest.fixture
def signed_up(db):
    client = APIClient()
    response = client.post("/api/v1/auth/signup", SIGNUP, format="json")
    assert response.status_code == 201
    return client


def _link(message) -> str:
    return re.search(r"(http\S+)", message.body).group(1)


# --- Inscription


@pytest.mark.django_db
def test_signup_creates_an_active_seller_and_logs_in():
    """DEC-116 : compte actif tout de suite, sans pièce d'identité ni validation par l'admin."""
    client = APIClient()

    body = client.post("/api/v1/auth/signup", SIGNUP, format="json").json()

    assert body["role"] == "seller"
    assert body["email"] == "awa.diop@example.com"
    assert body["seller"]["phone"] == "+221770000001"
    assert body["seller"]["status"] == "approved"
    assert body["seller"]["email_verified"] is False
    assert body["seller"]["payout_set"] is False
    profile = SellerProfile.objects.get()
    assert profile.legal_status == "individual" and profile.reviewed_by is None
    assert profile.reviewed_at is not None and profile.terms_accepted_at is not None
    assert client.get("/api/v1/auth/me").status_code == 200


@pytest.mark.django_db
def test_signup_never_creates_an_admin_even_if_asked():
    """CLAUDE.md : aucun droit admin par défaut ; le champ « role » est ignoré."""
    body = (
        APIClient()
        .post("/api/v1/auth/signup", {**SIGNUP, "role": "admin", "is_staff": True}, format="json")
        .json()
    )

    assert body["role"] == "seller"
    profile = SellerProfile.objects.get()
    assert not profile.user.is_staff and not profile.user.is_superuser


@pytest.mark.django_db
def test_signup_sends_an_email_confirmation_link():
    APIClient().post("/api/v1/auth/signup", SIGNUP, format="json")

    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["awa.diop@example.com"]
    assert "/confirmer-email?jeton=" in _link(mail.outbox[0])
    # DEC-117 : nouveau nom commercial, l'ancien n'apparaît plus.
    assert "Access Digital Groupe" in mail.outbox[0].subject
    assert "VISEND" not in mail.outbox[0].subject + mail.outbox[0].body


@pytest.mark.django_db
def test_an_already_used_email_is_refused_whatever_the_case(signed_up):
    other = {**SIGNUP, "email": "AWA.DIOP@example.com", "phone": "770000002"}

    response = APIClient().post("/api/v1/auth/signup", other, format="json")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


@pytest.mark.django_db
def test_an_already_used_phone_is_refused(signed_up):
    other = {**SIGNUP, "email": "autre@example.com"}

    response = APIClient().post("/api/v1/auth/signup", other, format="json")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "phone_taken"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "value", "code"),
    [("email", "pas-un-email", "invalid_email"), ("phone", "12", "invalid_phone")],
)
def test_invalid_email_or_phone_is_refused(field, value, code):
    response = APIClient().post("/api/v1/auth/signup", {**SIGNUP, field: value}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == code


@pytest.mark.django_db
def test_both_passwords_must_match():
    response = APIClient().post(
        "/api/v1/auth/signup", {**SIGNUP, "password_confirm": "Autre-chose-2026"}, format="json"
    )

    assert response.status_code == 400
    assert "password_confirm" in str(response.json())
    assert not SellerProfile.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("accept", [False, None])
def test_signup_requires_accepting_the_terms(accept):
    payload = {**SIGNUP, "accept_terms": accept}

    response = APIClient().post("/api/v1/auth/signup", payload, format="json")

    assert response.status_code == 400
    assert not SellerProfile.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("password", "accepted"),
    [("Court-1", False), ("password123", False), ("Baobab-dakar", True)],
)
def test_password_needs_8_characters_and_must_not_be_common(password, accepted):
    payload = {**SIGNUP, "password": password, "password_confirm": password}

    response = APIClient().post("/api/v1/auth/signup", payload, format="json")

    assert (response.status_code == 201) is accepted


# --- Connexion par e-mail


@pytest.mark.parametrize("email", ["awa.diop@example.com", "  AWA.Diop@Example.COM "])
def test_login_with_the_email_in_any_case(signed_up, email):
    client = APIClient()

    response = client.post(
        "/api/v1/auth/login", {"email": email, "password": PASSWORD}, format="json"
    )

    assert response.status_code == 200
    assert response.json()["seller"]["full_name"] == "Awa Diop"


def test_the_phone_no_longer_logs_in(signed_up):
    response = APIClient().post(
        "/api/v1/auth/login", {"email": "770000001", "password": PASSWORD}, format="json"
    )

    assert response.json()["error"]["code"] == "invalid_credentials"


def test_a_wrong_password_gets_a_neutral_message(signed_up):
    response = APIClient().post(
        "/api/v1/auth/login",
        {"email": "awa.diop@example.com", "password": "pas-le-bon"},
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["error"]["message"] == "E-mail ou mot de passe incorrect."


@pytest.mark.django_db
def test_an_unknown_account_gets_the_same_neutral_message():
    response = APIClient().post(
        "/api/v1/auth/login", {"email": "inconnu@example.com", "password": "x"}, format="json"
    )

    assert response.json()["error"]["message"] == "E-mail ou mot de passe incorrect."


def test_an_admin_logs_in_with_its_email(admin_user):
    admin_user.email = "fondateur@example.com"
    admin_user.save()

    body = (
        APIClient()
        .post(
            "/api/v1/auth/login",
            {"email": "fondateur@example.com", "password": "Mot-de-passe-admin-1"},
            format="json",
        )
        .json()
    )

    assert body["role"] == "admin"


def test_logout_ends_the_session(signed_up):
    assert signed_up.post("/api/v1/auth/logout").status_code == 204
    assert signed_up.get("/api/v1/auth/me").status_code == 403


@pytest.mark.django_db
def test_me_requires_a_session():
    assert APIClient().get("/api/v1/auth/me").status_code == 403


@pytest.mark.django_db
def test_adr0006_login_is_protected_against_csrf():
    """Même un visiteur non connecté doit présenter le jeton CSRF (anti « login CSRF »)."""
    client = APIClient(enforce_csrf_checks=True)
    payload = {"email": "x@example.com", "password": "y"}

    assert client.post("/api/v1/auth/login", payload, format="json").status_code == 403

    client.get("/api/v1/auth/csrf")
    token = client.cookies["csrftoken"].value
    response = client.post("/api/v1/auth/login", payload, format="json", HTTP_X_CSRFTOKEN=token)
    assert response.status_code == 400  # le CSRF passe ; les identifiants sont faux


def test_login_attempts_are_limited(signed_up, monkeypatch):
    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"auth": "3/min"})
    client = APIClient()
    payload = {"email": "awa.diop@example.com", "password": "faux"}

    codes = [
        client.post("/api/v1/auth/login", payload, format="json").status_code for _ in range(4)
    ]

    assert codes == [400, 400, 400, 429]


# --- Confirmation de l'e-mail


def test_the_link_confirms_the_email(signed_up):
    token = _link(mail.outbox[-1]).split("jeton=")[1]

    response = APIClient().post("/api/v1/auth/email/confirm", {"token": token}, format="json")

    assert response.status_code == 204
    assert signed_up.get("/api/v1/auth/me").json()["seller"]["email_verified"] is True


@pytest.mark.django_db
def test_a_forged_link_is_refused():
    response = APIClient().post("/api/v1/auth/email/confirm", {"token": "faux"}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_token"


def test_the_seller_can_ask_for_a_new_link(signed_up):
    mail.outbox.clear()

    assert signed_up.post("/api/v1/auth/email/resend").status_code == 204
    assert len(mail.outbox) == 1


# --- Mot de passe oublié


def test_forgot_password_sends_a_single_use_link(signed_up):
    mail.outbox.clear()
    client = APIClient()

    assert (
        client.post(
            "/api/v1/auth/password/forgot", {"email": "AWA.diop@example.com"}, format="json"
        ).status_code
        == 204
    )
    link = _link(mail.outbox[0])
    uid = re.search(r"uid=([^&]+)", link).group(1)
    token = re.search(r"jeton=(\S+)", link).group(1)
    new = "Nouveau-mot-de-passe-2026"
    reset = {"uid": uid, "token": token, "password": new, "password_confirm": new}

    assert client.post("/api/v1/auth/password/reset", reset, format="json").status_code == 204
    login = client.post(
        "/api/v1/auth/login", {"email": "awa.diop@example.com", "password": new}, format="json"
    )
    assert login.status_code == 200
    # Le lien ne sert qu'une fois.
    again = client.post("/api/v1/auth/password/reset", reset, format="json")
    assert again.json()["error"]["code"] == "invalid_token"


@pytest.mark.django_db
def test_forgot_password_does_not_reveal_unknown_accounts():
    response = APIClient().post(
        "/api/v1/auth/password/forgot", {"email": "inconnu@example.com"}, format="json"
    )

    assert response.status_code == 204
    assert mail.outbox == []


# --- Compte de versement (dans « Compte », avant le premier versement)


def test_the_seller_sets_the_payout_account_later(signed_up):
    payload = {"wallet": "wave", "phone": "77 000 00 01", "account_name": "Awa Diop"}

    body = signed_up.put("/api/v1/seller/payout-account", payload, format="json").json()

    assert body["seller"]["payout_set"] is True
    profile = SellerProfile.objects.get()
    assert (profile.payout_wallet, profile.payout_phone) == ("wave", "+221770000001")


def test_a_payout_account_needs_a_holder_name(signed_up):
    payload = {"wallet": "wave", "phone": "770000001", "account_name": "  "}

    response = signed_up.put("/api/v1/seller/payout-account", payload, format="json")

    assert response.status_code == 400


def test_an_admin_cannot_use_the_seller_payout_route(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    payload = {"wallet": "wave", "phone": "770000001", "account_name": "X"}

    assert client.put("/api/v1/seller/payout-account", payload, format="json").status_code == 403


@pytest.mark.django_db
def test_two_accounts_cannot_share_an_email():
    User = get_user_model()
    User.objects.create_user(username="a", email="x@example.com", password="p")

    with pytest.raises(Exception):  # noqa: B017 — contrainte unique de la base
        User.objects.create_user(username="b", email="X@example.com", password="p")
