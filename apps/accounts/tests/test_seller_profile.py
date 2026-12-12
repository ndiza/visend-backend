from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile


@pytest.mark.django_db
def test_new_user_is_a_seller_never_an_admin():
    """CLAUDE.md : aucune inscription ne crée d'admin."""
    user = get_user_model().objects.create_user(username="nouveau", password="Mdp-test-123")

    assert user.role == "seller"
    assert not user.is_staff
    assert not user.is_superuser


@pytest.mark.django_db
def test_unknown_role_is_rejected_by_the_database():
    user = get_user_model().objects.create_user(username="nouveau", password="Mdp-test-123")
    user.role = "superadmin"

    with pytest.raises(IntegrityError), transaction.atomic():
        user.save()


@pytest.mark.django_db
def test_each_user_gets_its_own_public_id():
    """database-design §1 : identifiant public non devinable."""
    first = get_user_model().objects.create_user(username="a", password="Mdp-test-123")
    second = get_user_model().objects.create_user(username="b", password="Mdp-test-123")

    assert first.public_id != second.public_id


def test_dec75_new_seller_waits_for_admin_review(seller):
    """DEC-75 : validation par l'admin avant la première commande."""
    assert seller.status == SellerProfile.Status.PENDING_REVIEW


def test_dec75_approval_requires_a_reviewer_and_a_date(seller):
    seller.status = SellerProfile.Status.APPROVED

    with pytest.raises(IntegrityError), transaction.atomic():
        seller.save()


def test_dec75_approved_seller_with_reviewer_is_accepted(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()

    seller.refresh_from_db()
    assert seller.status == SellerProfile.Status.APPROVED


def test_dec75_phone_is_unique(make_seller):
    make_seller(phone="+221770009999")

    with pytest.raises(IntegrityError), transaction.atomic():
        make_seller(phone="+221770009999")


def test_dec74_individuals_and_companies_are_accepted(make_seller):
    individual = make_seller(legal_status=SellerProfile.LegalStatus.INDIVIDUAL)
    company = make_seller(legal_status=SellerProfile.LegalStatus.COMPANY, ninea="123456789")

    assert {individual.legal_status, company.legal_status} == {"individual", "company"}


def test_dec75_id_document_is_stored_outside_public_media(seller, tmp_path, settings):
    """DEC-75 : la CNI n'est jamais rangée avec les médias publics, et son nom est aléatoire."""
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    settings.MEDIA_ROOT = tmp_path / "public"

    seller.id_document.save("cni-awa-diop.jpg", ContentFile(b"fake-image"), save=True)

    stored = Path(seller.id_document.path)
    assert stored.is_relative_to(settings.PRIVATE_MEDIA_ROOT)
    assert not stored.is_relative_to(settings.MEDIA_ROOT)
    assert "awa" not in stored.name
    assert stored.suffix == ".jpg"


def test_private_media_root_is_distinct_from_media_root():
    assert Path(settings.PRIVATE_MEDIA_ROOT) != Path(settings.MEDIA_ROOT)


def test_dec75_id_document_has_no_public_url(seller, tmp_path, settings):
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    seller.id_document.save("cni.jpg", ContentFile(b"fake-image"), save=True)

    with pytest.raises(ValueError):
        _ = seller.id_document.url


# --- Plan de test B1 (H1 : périmètre étendu à la pièce d'identité) ------------------------


def test_B1_12_html_filename_with_real_png_bytes_is_never_stored_as_html(
    seller, tmp_path, settings
):
    """CNI : upload d'un fichier .html dont le contenu est en réalité un PNG. `services.py`
    vérifie l'extension (liste blanche) avant même de lire la signature binaire : un ".html"
    est donc toujours refusé (400 invalid_document), jamais stocké sous aucun nom — assertion
    stricte (aller-retour 1/3), pas de double issue possible ici."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.accounts.services import AccountError, submit_verification_documents

    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    seller.phone_verified_at = timezone.now()
    seller.save()
    payload = b"\x89PNG\r\n\x1a\n" + b"0" * 32

    with pytest.raises(AccountError) as exc:
        submit_verification_documents(
            seller,
            id_document=SimpleUploadedFile("piege.html", payload, content_type="text/html"),
            payout_wallet=SellerProfile.PayoutWallet.WAVE,
            payout_phone="+221770000099",
            payout_account_name="Awa Diop",
        )

    assert exc.value.code == "invalid_document"
    seller.refresh_from_db()
    assert not seller.id_document


# --- Non-régression (relecture D) : documents_locked une fois le compte déjà examiné ----------


@pytest.mark.django_db
def test_D_an_already_reviewed_seller_cannot_resubmit_verification_documents(
    make_seller, admin_user, tmp_path, settings
):
    """DEC-75 : une fois le compte approuvé ou suspendu, la CNI et le compte de versement
    déposés ne peuvent plus être modifiés par ce même dépôt (contacter Access Digital
    Groupe à la place) — via la vraie route API, pas seulement `services.py`."""
    from django.core.files.uploadedfile import SimpleUploadedFile
    from rest_framework.test import APIClient

    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    seller = make_seller()
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    client = APIClient()
    client.force_login(seller.user)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32

    response = client.put(
        "/api/v1/seller/profile/verification",
        {
            "id_document": SimpleUploadedFile("cni.png", png, content_type="image/png"),
            "payout_wallet": "wave",
            "payout_phone": "+221770000099",
            "payout_account_name": "Awa Diop",
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "documents_locked"
    seller.refresh_from_db()
    assert not seller.id_document
