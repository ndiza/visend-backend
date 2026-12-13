"""Gestion des vendeurs par l'admin (UP-04, F-ADM-01, DEC-75, DEC-80, DEC-85)."""

import pytest
from django.core.files.base import ContentFile
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import SellerProfile
from apps.audit.models import AuditEvent
from apps.catalog.models import Product
from apps.logistics.models import DeliveryAttempt
from apps.orders.services import CustomerInfo, OrderLineRequest, create_order

URL = "/api/v1/admin/sellers"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def admin_client(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def candidate(make_seller, settings, tmp_path):
    """Vendeur qui a confirmé son téléphone et déposé sa CNI et son compte de versement."""
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    seller = make_seller(full_name="Awa Diop")
    seller.phone_verified_at = timezone.now()
    seller.id_document.save("cni.png", ContentFile(PNG), save=False)
    seller.payout_wallet, seller.payout_phone, seller.payout_account_name = (
        "wave",
        "+221770000001",
        "Awa Diop",
    )
    seller.save()
    return seller


def test_dec75_the_admin_sees_who_to_review(admin_client, candidate, make_seller):
    make_seller()  # un autre vendeur, aussi en attente

    body = admin_client.get(f"{URL}?status=pending_review").json()

    assert body["count"] == 2
    detail = admin_client.get(f"{URL}/{candidate.public_id}").json()
    assert detail["payout"] == {
        "wallet": "wave",
        "phone": "+221770000001",
        "account_name": "Awa Diop",
        "changed_at": None,
        "hold_until": None,
    }
    assert detail["phone_verified"] is True and detail["documents_submitted"] is True


def test_dec158_c_the_admin_sees_the_payout_change_date_and_hold(admin_client, candidate):
    """Conception §3.4 (DEC-158) : la fiche vendeur admin ajoute `payout.changed_at` et
    `payout.hold_until` (étiquette « compte modifié il y a moins de 72 h »)."""
    from datetime import timedelta

    candidate.payout_changed_at = timezone.now() - timedelta(hours=1)
    candidate.save()

    detail = admin_client.get(f"{URL}/{candidate.public_id}").json()

    assert detail["payout"]["changed_at"] is not None
    assert detail["payout"]["hold_until"] is not None


def test_dec75_viewing_the_id_card_is_recorded_in_the_audit_log(
    admin_client, candidate, admin_user
):
    response = admin_client.get(f"{URL}/{candidate.public_id}/id-document")

    assert response.status_code == 200
    assert b"".join(response.streaming_content) == PNG
    assert response["Cache-Control"] == "no-store"
    event = AuditEvent.objects.get(action="seller.id_document.viewed")
    assert (event.actor_id, event.object_id) == (admin_user.id, str(candidate.public_id))


def test_dec75_approval_and_its_audit_trail(admin_client, candidate, admin_user):
    body = admin_client.post(f"{URL}/{candidate.public_id}/approve").json()

    assert body["status"] == "approved"
    candidate.refresh_from_db()
    assert candidate.reviewed_by_id == admin_user.id
    assert AuditEvent.objects.filter(
        action="seller.approved", object_id=str(candidate.public_id)
    ).exists()


def test_dec75_no_approval_without_documents(admin_client, make_seller):
    seller = make_seller()
    seller.phone_verified_at = timezone.now()
    seller.save()

    response = admin_client.post(f"{URL}/{seller.public_id}/approve")

    assert response.json()["error"]["code"] == "documents_missing"


def test_dec75_no_approval_without_a_confirmed_phone(admin_client, make_seller):
    response = admin_client.post(f"{URL}/{make_seller().public_id}/approve")

    assert response.json()["error"]["code"] == "phone_not_verified"


def test_a_rejection_needs_a_reason_that_the_seller_will_see(admin_client, candidate):
    assert (
        admin_client.post(f"{URL}/{candidate.public_id}/reject", {"reason": ""}).status_code == 400
    )

    body = admin_client.post(
        f"{URL}/{candidate.public_id}/reject", {"reason": "Photo illisible"}, format="json"
    ).json()

    assert (body["status"], body["review_note"]) == ("rejected", "Photo illisible")


def test_dec80_suspension_hides_the_catalog_then_reactivation_restores_it(
    admin_client, candidate, subscribe, seller_client, product
):
    admin_client.post(f"{URL}/{candidate.public_id}/approve")
    subscribe(candidate, 1)
    seller = seller_client(candidate)
    assert seller.get("/api/v1/seller/products").json()["count"] == 1

    body = admin_client.post(
        f"{URL}/{candidate.public_id}/suspend", {"reason": "Trop de refus"}, format="json"
    ).json()
    assert body["status"] == "suspended"
    assert seller.get("/api/v1/seller/products").json()["count"] == 0

    admin_client.post(f"{URL}/{candidate.public_id}/reactivate")
    assert seller.get("/api/v1/seller/products").json()["count"] == 1


def test_only_an_approved_seller_can_be_suspended(admin_client, candidate):
    response = admin_client.post(
        f"{URL}/{candidate.public_id}/suspend", {"reason": "x"}, format="json"
    )

    assert response.json()["error"]["code"] == "invalid_review"


def test_dec85_the_admin_sees_the_refusal_rate(
    admin_client, make_ordering_seller, dakar, admin_user
):
    seller = make_ordering_seller(level=1)
    product = Product.objects.create(
        name="Montre",
        description="d",
        price_xof=15_000,
        commission_xof=3_000,
        stock_available=10,
        status="published",
    )
    orders = [
        create_order(
            seller=seller,
            lines=[OrderLineRequest(product.public_id, 1)],
            customer=CustomerInfo("Client", "+221770000001", "Adresse", "Repère"),
            delivery_city_id=dakar.id,
            client_confirmed=True,
        ).order
        for _ in range(4)
    ]
    for order, outcome in zip(orders[:3], ["refused", "delivered", "unreachable"], strict=True):
        DeliveryAttempt.objects.create(order=order, outcome=outcome, recorded_by=admin_user)

    refusals = admin_client.get(f"{URL}/{seller.public_id}").json()["refusals"]

    assert refusals == {"orders_attempted": 3, "orders_refused": 1, "refusal_rate_percent": 33}


def test_a_seller_cannot_touch_the_admin_seller_routes(candidate, seller_client, make_seller):
    other = seller_client(make_seller())

    assert other.get(URL).status_code == 403
    assert other.post(f"{URL}/{candidate.public_id}/approve").status_code == 403
    assert other.get(f"{URL}/{candidate.public_id}/id-document").status_code == 403
    candidate.refresh_from_db()
    assert candidate.status == SellerProfile.Status.PENDING_REVIEW


def test_the_seller_sees_the_reason_of_a_rejection(admin_client, candidate, seller_client):
    admin_client.post(
        f"{URL}/{candidate.public_id}/reject", {"reason": "Photo illisible"}, format="json"
    )

    me = seller_client(candidate).get("/api/v1/auth/me").json()

    assert (me["seller"]["status"], me["seller"]["review_note"]) == ("rejected", "Photo illisible")


def test_dec116_the_admin_sees_email_and_payout_state(admin_client, make_seller):
    """DEC-116 : connexion par e-mail ; l'admin voit l'e-mail, sa confirmation et le compte."""
    seller = make_seller(full_name="Awa Diop")
    seller.user.email = "awa.diop@example.com"
    seller.user.save()
    seller.email_verified_at = timezone.now()
    seller.save()

    detail = admin_client.get(f"{URL}/{seller.public_id}").json()
    assert detail["email"] == "awa.diop@example.com"
    assert detail["email_verified"] is True
    assert detail["payout_set"] is False

    found = admin_client.get(f"{URL}?search=awa.diop@").json()
    assert [row["id"] for row in found["results"]] == [str(seller.public_id)]


# --- Lot L4 (DEC-163) : lecture seule d'un vendeur suspendu, hors contestation ---------------


def _suspend(candidate, admin_client):
    admin_client.post(f"{URL}/{candidate.public_id}/approve")
    admin_client.post(
        f"{URL}/{candidate.public_id}/suspend", {"reason": "Trop de refus"}, format="json"
    )  # noqa: E501
    return candidate


def test_L4_B_29_a_suspended_seller_keeps_read_only_access_to_its_history(
    candidate, admin_client, subscribe, seller_client, product, make_order
):
    _suspend(candidate, admin_client)
    order = make_order(seller=candidate)
    client = seller_client(candidate)

    assert client.get(f"/api/v1/seller/orders/{order.public_id}").status_code == 200
    assert client.get("/api/v1/seller/orders").status_code == 200
    assert client.get("/api/v1/seller/commissions").status_code == 200
    assert client.get("/api/v1/seller/payouts").status_code == 200
    assert client.get("/api/v1/seller/messages").status_code == 200


def test_L4_B_30_a_suspended_seller_cannot_browse_the_catalog_nor_order(
    candidate, admin_client, seller_client, product
):
    """Non-régression explicite (déjà conforme avant L4, DEC-80)."""
    _suspend(candidate, admin_client)
    client = seller_client(candidate)

    assert client.get("/api/v1/seller/products").json()["count"] == 0


def test_L4_B_31_a_suspended_seller_cannot_change_its_payout_account(
    candidate, admin_client, seller_client
):  # noqa: E501
    _suspend(candidate, admin_client)

    response = seller_client(candidate).put(
        "/api/v1/seller/payout-account",
        {"wallet": "orange_money", "phone": "+221770000099", "account_name": "Autre"},
        format="json",
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_suspended"


# --- L4-R-01, L4-R-02 (non-régression DEC-80) ------------------------------------------------


def test_L4_R_01_commissions_stay_frozen_for_a_suspended_seller_before_any_appeal(
    candidate, admin_client, make_order
):
    from apps.commissions.models import Commission
    from apps.commissions.services import CommissionError, create_payout

    admin_client.post(f"{URL}/{candidate.public_id}/approve")
    candidate.refresh_from_db()
    commission = Commission.objects.create(
        order=make_order(seller=candidate),
        seller=candidate,
        amount_xof=3_000,
        due_at=timezone.now(),  # noqa: E501
    )
    admin_client.post(f"{URL}/{candidate.public_id}/suspend", {"reason": "x"}, format="json")

    with pytest.raises(CommissionError) as error:
        create_payout([commission], admin=candidate.user)

    assert error.value.code == "seller_suspended"


def test_L4_R_02_in_progress_orders_are_not_automatically_changed_on_suspension(
    candidate, admin_client, make_order
):
    """DEC-80 : décision au cas par cas sur les commandes en cours, inchangée par L4."""
    admin_client.post(f"{URL}/{candidate.public_id}/approve")
    order = make_order(seller=candidate)
    before = order.status

    admin_client.post(f"{URL}/{candidate.public_id}/suspend", {"reason": "x"}, format="json")

    order.refresh_from_db()
    assert order.status == before
