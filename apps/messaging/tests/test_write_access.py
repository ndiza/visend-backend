"""Plan de test lot L4 (DEC-162) : droit d'écrire dans la messagerie selon l'abonnement et le
statut du compte. Conception §3.5 : `write_access(seller, now)` n'existe pas encore
(`apps/messaging/selectors.py`) : tout ce fichier échoue à la collecte (`ImportError`) tant que
le lot L4 n'est pas codé — c'est la « bonne raison » attendue par le plan de test.

H-17 : « abonnement en cours » inclut les 5 jours qui suivent l'échéance (grâce DEC-145/166/168).
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.messaging.selectors import write_access

SELLER = "/api/v1/seller/messages"
STATUS = "/api/v1/seller/messages/status"
ADMIN_LIST = "/api/v1/admin/conversations"


def _approve(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    return seller


# --- L4-B-01 à L4-B-03 : écriture refusée --------------------------------------------------


@pytest.mark.django_db
def test_L4_B_01_never_subscribed_seller_cannot_write(seller, admin_user, seller_client):
    _approve(seller, admin_user)
    from apps.messaging.models import Message

    response = seller_client(seller).post(SELLER, {"text": "Bonjour"}, format="json")

    assert response.status_code == 403
    body = response.json()["error"]
    assert body["code"] == "messaging_subscribers_only"
    assert body["details"]["reason"] == "no_subscription"
    assert not Message.objects.exists()


@pytest.mark.django_db
def test_L4_B_02_cut_off_seller_cannot_write(seller, admin_user, seller_client, subscribe):
    _approve(seller, admin_user)
    subscribe(
        seller,
        1,
        # Correction d'une erreur manifeste du plan de test : `starts_at` doit rester avant
        # `ends_at` (contrainte `subscription_period_ordered`), sans quoi la création échoue
        # avant même d'atteindre le scénario testé.
        starts_at=timezone.now() - timedelta(days=37),
        ends_at=timezone.now()
        - timedelta(days=6, hours=0)
        + timedelta(hours=0)
        - timedelta(seconds=0),  # noqa: E501
    )
    # Échéance il y a plus de 5 jours (grâce dépassée, DEC-145) : coupé.
    seller.subscriptions.update(ends_at=timezone.now() - timedelta(days=6))
    from apps.messaging.models import Message

    response = seller_client(seller).post(SELLER, {"text": "Bonjour"}, format="json")

    assert response.status_code == 403
    body = response.json()["error"]
    assert body["code"] == "messaging_subscribers_only"
    assert body["details"]["reason"] == "subscription_expired"
    assert not Message.objects.exists()


@pytest.mark.django_db
def test_L4_B_03_suspended_seller_cannot_write(seller, admin_user, seller_client, subscribe):
    _approve(seller, admin_user)
    subscribe(seller, 1)
    seller.status = SellerProfile.Status.SUSPENDED
    seller.save()
    from apps.messaging.models import Message

    response = seller_client(seller).post(SELLER, {"text": "Bonjour"}, format="json")

    assert response.status_code == 403
    body = response.json()["error"]
    assert body["code"] == "messaging_subscribers_only"
    assert body["details"]["reason"] == "account_suspended"
    assert not Message.objects.exists()


# --- L4-B-04, L4-B-05 : écriture permise ---------------------------------------------------


@pytest.mark.django_db
def test_L4_B_04_writing_is_allowed_during_the_5_day_grace_period(
    seller, admin_user, seller_client, subscribe
):
    """H-17 : échéance dépassée depuis 3 jours seulement (grâce DEC-145/166/168)."""
    _approve(seller, admin_user)
    subscribe(seller, 1)
    # Correction d'une erreur manifeste du plan de test : `starts_at` (défaut : hier) doit
    # rester avant `ends_at`, sinon l'écriture viole `subscription_period_ordered`.
    seller.subscriptions.update(
        starts_at=timezone.now() - timedelta(days=33), ends_at=timezone.now() - timedelta(days=3)
    )

    response = seller_client(seller).post(SELLER, {"text": "Bonjour"}, format="json")

    assert response.status_code == 201


@pytest.mark.django_db
def test_L4_B_05_writing_is_allowed_while_subscription_is_active(
    seller, admin_user, seller_client, subscribe
):
    _approve(seller, admin_user)
    subscribe(seller, 1)

    response = seller_client(seller).post(SELLER, {"text": "Bonjour"}, format="json")

    assert response.status_code == 201


# --- L4-B-06 : réabonnement -----------------------------------------------------------------


@pytest.mark.django_db
def test_L4_B_06_writing_resumes_automatically_after_resubscription(
    seller, admin_user, seller_client, subscribe
):
    _approve(seller, admin_user)
    client = seller_client(seller)

    refused = client.post(SELLER, {"text": "Bonjour"}, format="json")
    assert refused.status_code == 403

    subscribe(seller, 1)  # paiement confirmé (webhook) : nouvel abonnement actif

    allowed = client.post(SELLER, {"text": "Bonjour, encore là ?"}, format="json")
    assert allowed.status_code == 201


# --- L4-B-07, L4-B-08 : lecture et pièces jointes toujours accessibles ---------------------


@pytest.mark.django_db
def test_L4_B_07_reading_history_is_always_allowed_suspended_or_not_subscribed(
    seller, admin_user, seller_client
):
    from apps.messaging.models import Conversation, Message

    _approve(seller, admin_user)
    conversation = Conversation.objects.create(seller=seller)
    Message.objects.create(
        conversation=conversation, sender=Message.Sender.SELLER, author=seller.user, text="Ancien"
    )
    seller.status = SellerProfile.Status.SUSPENDED
    seller.save()

    response = seller_client(seller).get(SELLER)

    assert response.status_code == 200
    assert [m["text"] for m in response.json()] == ["Ancien"]


@pytest.mark.django_db
def test_L4_B_08_opening_an_old_attachment_is_always_allowed(
    seller, admin_user, seller_client, settings, tmp_path
):  # noqa: E501
    from django.core.files.base import ContentFile

    from apps.messaging.models import Conversation, Message, MessageAttachment

    settings.PRIVATE_MEDIA_ROOT = tmp_path
    _approve(seller, admin_user)
    conversation = Conversation.objects.create(seller=seller)
    message = Message.objects.create(
        conversation=conversation, sender=Message.Sender.SELLER, author=seller.user, text="Photo"
    )
    attachment = MessageAttachment(message=message, kind="image", size_bytes=4)
    attachment.file.save("colis.png", ContentFile(b"\x89PNG0000"), save=True)
    seller.status = SellerProfile.Status.SUSPENDED
    seller.save()

    response = seller_client(seller).get(f"/api/v1/messages/files/{attachment.public_id}")

    assert response.status_code == 200


# --- L4-B-09 : statut d'écriture -------------------------------------------------------------


@pytest.mark.django_db
def test_L4_B_09_status_endpoint_reflects_write_access(
    seller, admin_user, seller_client, subscribe
):  # noqa: E501
    _approve(seller, admin_user)
    client = seller_client(seller)

    not_subscribed = client.get(STATUS).json()
    assert not_subscribed["can_write"] is False
    assert not_subscribed["reason"] == "no_subscription"

    subscribe(seller, 1)

    subscribed = client.get(STATUS).json()
    assert subscribed["can_write"] is True
    assert subscribed["reason"] == "ok"
    for field in (
        "max_files_per_message",
        "files_left_today",
        "bytes_left_today",
        "max_image_bytes",
        "max_video_bytes",
    ):
        assert field in subscribed


# --- L4-B-10 : règle exacte de write_access (unitaire) --------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status, sub_state, expected_allowed, expected_reason",
    [
        (SellerProfile.Status.APPROVED, "none", False, "no_subscription"),
        (SellerProfile.Status.APPROVED, "active", True, "ok"),
        (SellerProfile.Status.APPROVED, "grace", True, "ok"),
        (SellerProfile.Status.APPROVED, "expired", False, "subscription_expired"),
        (SellerProfile.Status.SUSPENDED, "none", False, "account_suspended"),
        (SellerProfile.Status.SUSPENDED, "active", False, "account_suspended"),
        (SellerProfile.Status.SUSPENDED, "grace", False, "account_suspended"),
        (SellerProfile.Status.SUSPENDED, "expired", False, "account_suspended"),
        (SellerProfile.Status.REJECTED, "none", False, "no_subscription"),
    ],
)
def test_L4_B_10_write_access_exact_rule(
    seller, admin_user, subscribe, status, sub_state, expected_allowed, expected_reason
):
    now = timezone.now()
    seller.status = status
    seller.reviewed_by = admin_user
    seller.reviewed_at = now
    seller.save()
    # Correction d'une erreur manifeste du plan de test : `starts_at` (défaut : hier) doit
    # rester avant `ends_at`, sinon l'écriture viole `subscription_period_ordered`.
    if sub_state == "active":
        subscribe(seller, 1)
    elif sub_state == "grace":
        subscribe(seller, 1)
        seller.subscriptions.update(
            starts_at=now - timedelta(days=33), ends_at=now - timedelta(days=3)
        )
    elif sub_state == "expired":
        subscribe(seller, 1)
        seller.subscriptions.update(
            starts_at=now - timedelta(days=36), ends_at=now - timedelta(days=6)
        )

    access = write_access(seller, now)

    assert access.allowed is expected_allowed
    assert access.reason == expected_reason


# --- L4-B-18 : employé sans limite, y compris sur un vendeur jamais abonné (H-18) ------------
#
# Déplacé depuis test_messaging.py (relecture) : ce fichier seul laisse `seller` sans
# approbation ni abonnement par défaut, condition nécessaire à ce test (sinon il ne vérifie
# plus rien de spécifique à « jamais abonné », la fixture autouse de test_messaging.py
# approuvant et abonnant systématiquement `seller`).


@pytest.mark.django_db
def test_L4_B_18_staff_can_write_to_a_never_subscribed_seller(seller):
    from django.contrib.auth import get_user_model
    from rest_framework.test import APIClient

    assert seller.status != SellerProfile.Status.APPROVED
    assert not seller.subscriptions.exists()

    staff_user = get_user_model().objects.create_user(
        username="employe-test", password="Mot-de-passe-employe-1", role="staff"
    )
    staff_client = APIClient()
    staff_client.force_login(staff_user)

    response = staff_client.post(
        f"{ADMIN_LIST}/{seller.public_id}/messages", {"text": "Bonjour"}, format="json"
    )

    assert response.status_code == 201
