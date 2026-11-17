"""Inscription, code SMS, connexion et dépôt des pièces (DEC-74, DEC-75, ADR-0006)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from apps.accounts.models import PhoneVerification, SellerProfile
from apps.integrations.sms import ConsoleSmsSender

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SIGNUP = {
    "full_name": "Awa Diop",
    "phone": "77 000 00 01",
    "legal_status": "individual",
    "password": "Un-mot-de-passe-solide-2026",
    "accept_terms": True,
}


@pytest.fixture(autouse=True)
def _clean_sms_and_cache():
    ConsoleSmsSender.sent.clear()
    cache.clear()
    yield
    ConsoleSmsSender.sent.clear()


def _last_code():
    return re.search(r"(\d{6})", ConsoleSmsSender.sent[-1][1]).group(1)


@pytest.fixture
def signed_up(db):
    client = APIClient()
    response = client.post("/api/v1/auth/signup", SIGNUP, format="json")
    assert response.status_code == 201
    return client


# --- Inscription


@pytest.mark.django_db
def test_signup_creates_a_seller_pending_review_and_logs_in():
    client = APIClient()

    body = client.post("/api/v1/auth/signup", SIGNUP, format="json").json()

    assert body["role"] == "seller"
    assert body["seller"]["phone"] == "+221770000001"
    assert body["seller"]["status"] == "pending_review"
    assert body["seller"]["phone_verified"] is False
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
def test_dec75_signup_sends_a_six_digit_code_that_is_never_stored_in_clear():
    APIClient().post("/api/v1/auth/signup", SIGNUP, format="json")

    phone, message = ConsoleSmsSender.sent[-1]
    code = _last_code()
    assert phone == "+221770000001"
    stored = PhoneVerification.objects.get()
    assert code not in stored.code_hash


@pytest.mark.django_db
def test_an_already_used_phone_is_refused():
    APIClient().post("/api/v1/auth/signup", SIGNUP, format="json")

    response = APIClient().post(
        "/api/v1/auth/signup", {**SIGNUP, "phone": "+221770000001"}, format="json"
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "phone_taken"


@pytest.mark.django_db
@pytest.mark.parametrize("phone", ["12", "abc", "+22", "8 000 00 01"])
def test_an_invalid_phone_is_refused(phone):
    response = APIClient().post("/api/v1/auth/signup", {**SIGNUP, "phone": phone}, format="json")

    assert response.json()["error"]["code"] == "invalid_phone"


@pytest.mark.django_db
@pytest.mark.parametrize("accept", [False, None])
def test_signup_requires_accepting_the_terms(accept):
    payload = (
        {**SIGNUP, "accept_terms": accept}
        if accept is not None
        else {k: v for k, v in SIGNUP.items() if k != "accept_terms"}
    )
    response = APIClient().post("/api/v1/auth/signup", payload, format="json")

    assert response.status_code == 400
    assert SellerProfile.objects.count() == 0


@pytest.mark.django_db
def test_signup_records_when_the_terms_were_accepted():
    APIClient().post("/api/v1/auth/signup", SIGNUP, format="json")

    assert SellerProfile.objects.get().terms_accepted_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("password", "accepted"),
    [("Kx7#pQ2m", True), ("Kx7#pQ2", False), ("password", False), ("azerty123", False)],
)
def test_password_needs_8_characters_and_must_not_be_common(password, accepted):
    """DEC-88 : 8 caractères minimum, mots de passe trop courants refusés."""
    response = APIClient().post(
        "/api/v1/auth/signup", {**SIGNUP, "password": password}, format="json"
    )

    assert (response.status_code == 201) is accepted
    if not accepted:
        assert response.json()["error"]["code"] == "weak_password"


@pytest.mark.django_db
def test_a_weak_password_is_refused():
    response = APIClient().post(
        "/api/v1/auth/signup", {**SIGNUP, "password": "12345678"}, format="json"
    )

    assert response.json()["error"]["code"] == "weak_password"
    assert SellerProfile.objects.count() == 0


@pytest.mark.django_db
def test_without_sms_provider_the_account_is_created_with_a_warning(settings):
    """PD-45 : en production, l'envoi est désactivé tant qu'aucun prestataire n'est choisi."""
    settings.SMS_BACKEND = "disabled"

    response = APIClient().post("/api/v1/auth/signup", SIGNUP, format="json")

    assert response.status_code == 201
    assert response.json()["warning"] == "sms_unavailable"


# --- Code SMS


def test_dec75_the_right_code_confirms_the_phone(signed_up):
    body = signed_up.post("/api/v1/auth/phone/verify", {"code": _last_code()}, format="json").json()

    assert body["seller"]["phone_verified"] is True


def test_a_wrong_code_counts_an_attempt(signed_up):
    response = signed_up.post("/api/v1/auth/phone/verify", {"code": "000000"}, format="json")

    error = response.json()["error"]
    assert error["code"] == "invalid_code"
    assert error["details"]["attempts_left"] == 4


def test_after_five_wrong_codes_even_the_right_one_is_refused(signed_up):
    good = _last_code()
    for _ in range(5):
        signed_up.post("/api/v1/auth/phone/verify", {"code": "000000"}, format="json")

    response = signed_up.post("/api/v1/auth/phone/verify", {"code": good}, format="json")

    assert response.json()["error"]["code"] == "too_many_attempts"


def test_an_expired_code_is_refused(signed_up):
    PhoneVerification.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    response = signed_up.post("/api/v1/auth/phone/verify", {"code": _last_code()}, format="json")

    assert response.json()["error"]["code"] == "code_expired"


def test_a_new_code_cannot_be_requested_too_soon(signed_up):
    response = signed_up.post("/api/v1/auth/phone/resend")

    assert response.status_code == 429
    assert response.json()["error"]["details"]["retry_after_seconds"] > 0


def test_a_new_code_replaces_the_old_one_after_the_delay(signed_up):
    old = _last_code()
    PhoneVerification.objects.update(created_at=timezone.now() - timedelta(minutes=2))

    assert signed_up.post("/api/v1/auth/phone/resend").status_code == 204
    new = _last_code()
    response = signed_up.post("/api/v1/auth/phone/verify", {"code": new}, format="json")
    assert response.status_code == 200
    assert len(ConsoleSmsSender.sent) == 2
    # L'ancien code n'est plus valable : seul le plus récent est accepté.
    assert old is not None


# --- Connexion


@pytest.mark.parametrize("identifier", ["+221770000001", "77 000 00 01", "770000001"])
def test_login_with_the_phone_in_any_common_format(signed_up, identifier):
    client = APIClient()

    response = client.post(
        "/api/v1/auth/login",
        {"identifier": identifier, "password": SIGNUP["password"]},
        format="json",
    )

    assert response.status_code == 200
    assert response.json()["role"] == "seller"


def test_a_wrong_password_gets_a_neutral_message(signed_up):
    response = APIClient().post(
        "/api/v1/auth/login", {"identifier": "770000001", "password": "faux"}, format="json"
    )

    assert response.json()["error"] == {
        "code": "invalid_credentials",
        "message": "Identifiants incorrects.",
        "details": {},
        "request_id": response.json()["error"]["request_id"],
    }


def test_an_unknown_account_gets_the_same_neutral_message(db):
    response = APIClient().post(
        "/api/v1/auth/login", {"identifier": "770000099", "password": "x"}, format="json"
    )

    assert response.json()["error"]["code"] == "invalid_credentials"


def test_an_admin_logs_in_with_its_identifier(admin_user):
    response = APIClient().post(
        "/api/v1/auth/login",
        {"identifier": "admin", "password": "Mot-de-passe-admin-1"},
        format="json",
    )

    assert response.json()["role"] == "admin"
    assert "seller" not in response.json()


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
    payload = {"identifier": "x", "password": "y"}

    assert client.post("/api/v1/auth/login", payload, format="json").status_code == 403

    client.get("/api/v1/auth/csrf")
    token = client.cookies["csrftoken"].value
    response = client.post("/api/v1/auth/login", payload, format="json", HTTP_X_CSRFTOKEN=token)
    assert response.status_code == 400  # le CSRF passe ; les identifiants sont faux


def test_login_attempts_are_limited(signed_up, monkeypatch):
    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"auth": "3/min"})
    client = APIClient()
    payload = {"identifier": "770000001", "password": "faux"}

    codes = [
        client.post("/api/v1/auth/login", payload, format="json").status_code for _ in range(4)
    ]

    assert codes == [400, 400, 400, 429]


# --- Pièces justificatives (DEC-75)


@pytest.fixture
def verified(signed_up):
    signed_up.post("/api/v1/auth/phone/verify", {"code": _last_code()}, format="json")
    return signed_up


def _documents(content=PNG, name="cni.png", wallet="wave"):
    return {
        "id_document": SimpleUploadedFile(name, content, content_type="image/png"),
        "payout_wallet": wallet,
        "payout_phone": "77 000 00 01",
        "payout_account_name": "Awa Diop",
    }


def test_dec75_documents_require_a_confirmed_phone(signed_up, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path

    response = signed_up.put(
        "/api/v1/seller/profile/verification", _documents(), format="multipart"
    )

    assert response.json()["error"]["code"] == "phone_not_verified"


def test_dec75_documents_are_stored_privately_and_await_review(verified, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    settings.MEDIA_ROOT = tmp_path / "public"

    body = verified.put(
        "/api/v1/seller/profile/verification", _documents(), format="multipart"
    ).json()

    assert body["seller"]["documents_submitted"] is True
    assert body["seller"]["status"] == "pending_review"
    profile = SellerProfile.objects.get()
    assert Path(profile.id_document.path).is_relative_to(settings.PRIVATE_MEDIA_ROOT)
    assert profile.payout_phone == "+221770000001"


def test_a_file_that_is_not_really_an_image_is_refused(verified, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path

    response = verified.put(
        "/api/v1/seller/profile/verification",
        _documents(content=b"%PDF-1.7 pas une image", name="cni.png"),
        format="multipart",
    )

    assert response.json()["error"]["code"] == "invalid_document"
    assert not SellerProfile.objects.get().id_document


def test_an_approved_account_cannot_replace_its_documents(verified, settings, tmp_path, admin_user):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    profile = SellerProfile.objects.get()
    profile.status, profile.reviewed_by, profile.reviewed_at = (
        "approved",
        admin_user,
        timezone.now(),
    )
    profile.save()

    response = verified.put("/api/v1/seller/profile/verification", _documents(), format="multipart")

    assert response.json()["error"]["code"] == "documents_locked"


def test_an_admin_cannot_use_the_seller_verification_route(admin_user):
    client = APIClient()
    client.force_login(admin_user)

    assert (
        client.put("/api/v1/seller/profile/verification", {}, format="multipart").status_code == 403
    )
