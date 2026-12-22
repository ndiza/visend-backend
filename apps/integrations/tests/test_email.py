"""E-mails transactionnels (DEC-116, DEC-128)."""

import smtplib

import pytest
from django.core import mail
from django.core.checks import run_checks
from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounts.models import SellerProfile
from apps.integrations.email import send_action_email

SIGNUP = {
    "full_name": "Awa Diop",
    "email": "awa.diop@example.com",
    "phone": "77 000 00 01",
    "password": "Mot-de-passe-solide-2026",
    "password_confirm": "Mot-de-passe-solide-2026",
    "accept_terms": True,
}


def _send(**overrides):
    params = dict(
        to="awa@example.com",
        subject="Sujet",
        greeting="Bonjour,",
        intro="Ouvrez ce lien :",
        action_label="Ouvrir",
        link="https://site.example/x?a=1&b=<2>",
        outro="Fin.",
    )
    params.update(overrides)
    return send_action_email(**params)


def test_sends_text_and_branded_html():
    assert _send() is True
    message = mail.outbox[0]
    assert message.to == ["awa@example.com"]
    assert "https://site.example/x?a=1&b=<2>" in message.body
    html, mimetype = message.alternatives[0]
    assert mimetype == "text/html"
    assert "Access Digital Groupe" in html
    assert "Ouvrir" in html
    # Le lien est échappé dans le HTML (pas d'injection de balises).
    assert "&amp;b=&lt;2&gt;" in html and "<2>" not in html


def test_e2_e4_has_a_logo_a_fixed_signature_and_a_footer_with_contact():
    """E2, E4 (rapport marque, 22/12) : en-tête avec le logo, signature fixe et pied de page
    avec le contact, quel que soit `outro`."""
    assert _send() is True
    html = mail.outbox[0].alternatives[0][0]

    assert "icon-512.png" in html  # logo
    assert "L'équipe Access Digital Groupe" in html  # signature fixe
    assert "contact@accessdigitalgroupe.com" in html  # pied de page


def test_crlf_in_subject_is_sanitized_instead_of_raising(monkeypatch):
    """Un `full_name` avec CR/LF (ex. "Awa\\r\\nBcc: pirate@mail.com") ne doit jamais lever
    `BadHeaderError` : sinon la notification admin (apps/subscriptions/online.py) est perdue."""
    assert _send(subject="Paiement à régulariser : Awa\r\nDiop") is True
    message = mail.outbox[0]
    assert "\r" not in message.subject and "\n" not in message.subject
    assert message.subject == "Paiement à régulariser : Awa Diop"


def test_provider_failure_is_logged_without_the_link(monkeypatch, caplog):
    def boom(self, *args, **kwargs):
        raise smtplib.SMTPServerDisconnected("coupé")

    monkeypatch.setattr("django.core.mail.EmailMultiAlternatives.send", boom)
    assert _send(link="https://site.example/secret-token") is False
    assert "secret-token" not in caplog.text
    assert "awa@example.com" not in caplog.text


@pytest.mark.django_db
def test_signup_succeeds_even_if_the_provider_is_down(monkeypatch):
    def boom(self, *args, **kwargs):
        raise OSError("réseau coupé")

    monkeypatch.setattr("django.core.mail.EmailMultiAlternatives.send", boom)
    response = APIClient().post("/api/v1/auth/signup", SIGNUP, format="json")
    assert response.status_code == 201
    assert SellerProfile.objects.filter(phone="+221770000001").exists()


def _deploy_ids():
    return {m.id for m in run_checks(include_deployment_checks=True)}


@override_settings(EMAIL_HOST="", FRONTEND_URL="http://localhost:5173")
def test_deploy_check_warns_without_provider_and_with_local_url():
    ids = _deploy_ids()
    assert "visend.W001" in ids
    assert "visend.W002" in ids


@override_settings(EMAIL_HOST="smtp-relay.brevo.com", FRONTEND_URL="https://accessdigital.sn")
def test_deploy_check_is_quiet_when_configured():
    ids = _deploy_ids()
    assert "visend.W001" not in ids
    assert "visend.W002" not in ids
