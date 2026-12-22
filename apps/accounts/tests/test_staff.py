"""Employés (DEC-156) : créés par l'admin, tâches du quotidien, aucun chiffre financier."""

from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent

STAFF_API = "/api/v1/admin/staff"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def staff_user(db):
    return get_user_model().objects.create_user(
        username="employe-moussa@example.com",
        email="moussa@example.com",
        first_name="Moussa",
        password="Mot-de-passe-employe-1",
        role="staff",
    )


@pytest.fixture
def staff(staff_user):
    client = APIClient()
    client.force_login(staff_user)
    return client


# --- Création par l'admin, invitation, connexion


def test_the_admin_adds_an_employee_who_gets_a_link_to_choose_a_password(admin):
    response = admin.post(
        STAFF_API, {"full_name": " Awa  Ndiaye ", "email": "Awa@Example.com"}, format="json"
    )

    assert response.status_code == 201
    data = response.json()
    assert data["full_name"] == "Awa Ndiaye"
    assert data["email"] == "awa@example.com"
    assert data["invitation_pending"] is True
    assert data["email_sent"] is True
    user = get_user_model().objects.get(email="awa@example.com")
    assert user.role == "staff"
    assert not user.has_usable_password()  # l'admin ne connaît jamais le mot de passe
    assert len(mail.outbox) == 1
    assert "/mot-de-passe/nouveau?uid=" in mail.outbox[0].body
    assert AuditEvent.objects.filter(action="staff.created").exists()


def test_an_address_already_used_is_refused(admin, seller):
    seller.user.email = "pris@example.com"
    seller.user.save()

    response = admin.post(STAFF_API, {"full_name": "X", "email": "PRIS@example.com"}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "email_taken"


def test_the_employee_chooses_a_password_then_logs_in_like_everyone(admin):
    admin.post(STAFF_API, {"full_name": "Awa", "email": "awa@example.com"}, format="json")
    link = urlparse(_link(mail.outbox[0].body))
    query = parse_qs(link.query)

    client = APIClient()
    reset = client.post(
        "/api/v1/auth/password/reset",
        {
            "uid": query["uid"][0],
            "token": query["jeton"][0],
            "password": "Nouveau-mdp-2026!",
            "password_confirm": "Nouveau-mdp-2026!",
        },
        format="json",
    )
    assert reset.status_code in (200, 204)

    login = client.post(
        "/api/v1/auth/login",
        {"email": "awa@example.com", "password": "Nouveau-mdp-2026!"},
        format="json",
    )
    assert login.status_code == 200
    assert login.json()["role"] == "staff"
    assert login.json()["full_name"] == "Awa"


def _link(body: str) -> str:
    return next(word for word in body.split() if "/mot-de-passe/nouveau?" in word)


def test_b13_the_invitation_link_is_refused_once_the_employee_is_deactivated(admin):
    """B-13 (rapport admin, 22/12) : le lien choisi-mot-de-passe d'un employé désactivé
    entre-temps doit être refusé, pas seulement la connexion qui suit."""
    created = admin.post(
        STAFF_API, {"full_name": "Awa", "email": "awa@example.com"}, format="json"
    ).json()
    link = urlparse(_link(mail.outbox[0].body))
    query = parse_qs(link.query)
    admin.post(f"{STAFF_API}/{created['id']}/active", {"is_active": False}, format="json")

    client = APIClient()
    reset = client.post(
        "/api/v1/auth/password/reset",
        {
            "uid": query["uid"][0],
            "token": query["jeton"][0],
            "password": "Nouveau-mdp-2026!",
            "password_confirm": "Nouveau-mdp-2026!",
        },
        format="json",
    )

    assert reset.status_code == 400
    assert reset.json()["error"]["code"] == "invalid_token"
    user = get_user_model().objects.get(email="awa@example.com")
    assert not user.has_usable_password()


def test_a_deactivated_employee_can_no_longer_work_nor_log_in(admin, staff, staff_user):
    response = admin.post(
        f"{STAFF_API}/{staff_user.public_id}/active", {"is_active": False}, format="json"
    )
    assert response.json()["is_active"] is False

    assert staff.get("/api/v1/admin/orders").status_code in (401, 403)
    login = APIClient().post(
        "/api/v1/auth/login",
        {"email": "moussa@example.com", "password": "Mot-de-passe-employe-1"},
        format="json",
    )
    assert login.status_code == 400
    assert AuditEvent.objects.filter(action="staff.deactivated").exists()


def test_only_the_admin_manages_employees(staff, seller_client, seller):
    assert staff.get(STAFF_API).status_code == 403
    assert (
        staff.post(STAFF_API, {"full_name": "X", "email": "x@x.sn"}, format="json").status_code
        == 403
    )
    assert seller_client(seller).get(STAFF_API).status_code == 403


def test_public_signup_never_creates_an_employee(db):
    assert get_user_model()._meta.get_field("role").default == "seller"


# --- Ce que l'employé peut faire


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/admin/orders",
        "/api/v1/admin/products",
        "/api/v1/admin/catalog/overview",
        "/api/v1/admin/categories",
        "/api/v1/admin/conversations",
        "/api/v1/admin/messages/unread",
        "/api/v1/admin/disputes",
        "/api/v1/admin/dashboard",
    ],
)
def test_the_employee_reaches_daily_work_screens(staff, path):
    assert staff.get(path).status_code == 200


def test_the_employee_sees_no_money_in_the_work_counters(staff, admin):
    mine = staff.get("/api/v1/admin/dashboard").json()
    full = admin.get("/api/v1/admin/dashboard").json()

    assert "commissions_due_xof" in full
    for key in ("commissions_due_xof", "commissions_due", "cash_to_confirm", "sellers_to_review"):
        assert key not in mine
    assert "orders_to_confirm" in mine


def test_the_employee_creates_a_product_with_its_prices(staff):
    response = staff.post(
        "/api/v1/admin/products",
        {
            "name": "Lampe",
            "description": "Rechargeable",
            "price_xof": 9_000,
            "commission_xof": 2_000,
            "purchase_price_xof": 5_000,
        },
        format="json",
    )

    assert response.status_code == 201, response.content
    assert response.json()["purchase_price_xof"] == 5_000  # il voit les prix de ses produits
    event = AuditEvent.objects.get(action="product.created")
    assert event.actor.role == "staff"


def test_the_employee_changes_a_product_price(staff, product):
    product.purchase_price_xof = 9_000
    product.save()

    response = staff.patch(
        f"/api/v1/admin/products/{product.public_id}", {"price_xof": 16_000}, format="json"
    )

    assert response.status_code == 200
    product.refresh_from_db()
    assert product.price_xof == 16_000
    assert AuditEvent.objects.filter(action="product.updated").exists()  # tracé (DEC-97)


def test_the_employee_records_stock(staff, product):
    response = staff.post(
        f"/api/v1/admin/products/{product.public_id}/stock",
        {"kind": "entry", "delta": 5, "reason": "Arrivage"},
        format="json",
    )
    assert response.status_code in (200, 201), response.content


def test_the_employee_moves_an_order_forward(staff, make_order):
    order = make_order()

    response = staff.post(
        f"/api/v1/admin/orders/{order.public_id}/transitions",
        {"to_status": "confirmed"},
        format="json",
    )

    assert response.status_code == 200, response.content
    event = AuditEvent.objects.filter(object_id=str(order.public_id)).latest("created_at")
    assert event.actor.role == "staff"  # chaque action est au nom de l'employé


# --- Ce qui reste à l'admin


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/admin/commissions",
        "/api/v1/admin/payouts",
        "/api/v1/admin/indicators",
        "/api/v1/admin/stats/timeline",
        "/api/v1/admin/stats/top",
        "/api/v1/admin/subscriptions",
        "/api/v1/admin/plans",
        "/api/v1/admin/sellers",
        "/api/v1/admin/journal",
        "/api/v1/admin/settings/catalog",
        "/api/v1/admin/settings/receiving-accounts",
        "/api/v1/admin/cities",
        "/api/v1/admin/delivery-zones",
        "/api/v1/admin/announcements",
        "/api/v1/admin/training-links",
    ],
)
def test_money_and_management_screens_stay_admin_only(staff, path):
    assert staff.get(path).status_code == 403


@pytest.mark.parametrize("action", ["cash-remittance", "mobile-payment", "customer-return"])
def test_the_employee_cannot_confirm_or_give_back_money(staff, make_order, action):
    order = make_order()
    assert (
        staff.post(
            f"/api/v1/admin/orders/{order.public_id}/{action}", {}, format="json"
        ).status_code
        == 403
    )


def test_the_employee_cannot_delete_a_product_nor_edit_categories(staff, product):
    assert staff.delete(f"/api/v1/admin/products/{product.public_id}").status_code == 403
    assert staff.post("/api/v1/admin/categories", {"name": "Z"}, format="json").status_code == 403


# --- L4-R-03 (non-régression DEC-156) : l'employé garde ses droits du quotidien -------------


def test_L4_R_03_the_employee_keeps_messaging_disputes_and_deliveries_despite_L4(
    staff, seller, make_order
):
    message = staff.post(
        f"/api/v1/admin/conversations/{seller.public_id}/messages",
        {"text": "Bonjour, où en êtes-vous ?"},
        format="json",
    )
    assert message.status_code == 201

    order = make_order(seller=seller)
    dispute_queue = staff.get("/api/v1/admin/disputes")  # file des litiges : lecture (IsTeam)
    assert dispute_queue.status_code == 200

    delivery = staff.post(
        f"/api/v1/admin/orders/{order.public_id}/transitions",
        {"to_status": "confirmed"},
        format="json",
    )
    assert delivery.status_code == 200
