"""Plan de test lot L4 (DEC-163) : contestation d'une suspension.

Conception §3.5/§4.3 : `apps/accounts/appeals.py` (`submit_appeal`, `answer_appeal`,
`close_pending_appeal_on_reactivation`) et le modèle `SuspensionAppeal` n'existent pas encore.
Tout ce fichier échoue à la collecte (`ImportError`/`ImproperlyConfigured`) tant que le lot L4
n'est pas codé : c'est la bonne raison attendue par le plan de test.

Hypothèses retenues (voir le plan, non validées par le fondateur) :
- H-21 : une nouvelle contestation est possible après une réponse « maintenue ».
- H-23 : l'e-mail de nouvelle contestation part à l'adresse de l'admin (fondateur).
- A-9 : une réactivation directe clôt la contestation en attente en « levée ».
- A-10 : les contestations ne sont visibles que par l'admin (pas l'employé).
"""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.appeals import submit_appeal
from apps.accounts.models import SellerProfile, SuspensionAppeal
from apps.accounts.services import reactivate_seller
from apps.audit.models import AuditEvent

SELLER_URL = "/api/v1/seller/suspension-appeal"
ADMIN_URL = "/api/v1/admin/sellers"


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


@pytest.fixture
def staff():
    staff_user = get_user_model().objects.create_user(
        username="employe-contestation", password="Mot-de-passe-employe-1", role="staff"
    )
    client = APIClient()
    client.force_login(staff_user)
    return client


@pytest.fixture
def suspended(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now() - timedelta(days=1)
    seller.review_note = "Trop de refus"
    seller.save()
    seller.status = SellerProfile.Status.SUSPENDED
    seller.reviewed_at = timezone.now()
    seller.save()
    # Correction d'une erreur manifeste du plan de test : le fixture `seller` du dépôt n'a pas
    # d'e-mail (chaîne vide) ; `send_action_email` l'ignore silencieusement (aucune exception,
    # mais aucun destinataire), ce qui ferait toujours échouer L4-B-55 (e-mail de réponse à la
    # contestation) indépendamment du code testé.
    seller.user.email = f"{seller.user.username}@example.com"
    seller.user.save(update_fields=["email"])
    return seller


# --- L4-B-35, L4-B-36 : soumission -----------------------------------------------------------


@pytest.mark.django_db
def test_L4_B_35_a_suspended_seller_without_a_pending_appeal_can_submit_one(
    suspended, seller_client
):
    response = seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "pending"
    assert body["respond_by"] is not None


@pytest.mark.django_db
def test_L4_B_36_text_must_be_between_1_and_1000_characters(suspended, seller_client):
    client = seller_client(suspended)

    empty = client.post(SELLER_URL, {"text": ""}, format="json")
    too_long = client.post(SELLER_URL, {"text": "a" * 1001}, format="json")

    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "text_required"
    assert too_long.status_code == 400
    assert too_long.json()["error"]["code"] == "text_too_long"


# --- L4-B-37, L4-B-38 : erreurs de soumission -------------------------------------------------


@pytest.mark.django_db
def test_L4_B_37_a_non_suspended_seller_cannot_appeal(seller, admin_user, seller_client):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()

    response = seller_client(seller).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_suspended"


@pytest.mark.django_db
def test_L4_B_38_a_second_appeal_is_refused_while_one_is_pending(suspended, seller_client):
    client = seller_client(suspended)
    client.post(SELLER_URL, {"text": "Première contestation."}, format="json")

    second = client.post(SELLER_URL, {"text": "Deuxième tentative."}, format="json")

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "appeal_pending"
    assert SuspensionAppeal.objects.filter(seller=suspended).count() == 1


# --- L4-B-39 : date limite = 5 jours (DEC-174) --------------------------------------------


@pytest.mark.django_db
def test_L4_B_39_response_deadline_is_5_calendar_days_later(suspended, monkeypatch):
    from datetime import UTC, datetime

    friday_10am = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)  # un vendredi
    monkeypatch.setattr(timezone, "now", lambda: friday_10am)

    appeal = submit_appeal(suspended, text="Je conteste.")

    # 5 jours calendaires plus tard : le mercredi suivant, à la même heure (DEC-174 : le
    # week-end compte).
    assert appeal.respond_by == datetime(2026, 12, 23, 10, 0, tzinfo=UTC)


# --- L4-B-40 : état courant ---------------------------------------------------------------


@pytest.mark.django_db
def test_L4_B_40_the_seller_can_read_the_current_appeal_state(suspended, seller_client):
    client = seller_client(suspended)
    client.post(SELLER_URL, {"text": "Je conteste."}, format="json")

    body = client.get(SELLER_URL).json()

    assert body["suspended"] is True
    assert body["can_appeal"] is False
    assert body["current"]["status"] == "pending"


# --- L4-B-41 à L4-B-45 : réponse de l'admin ---------------------------------------------------


@pytest.mark.django_db
def test_L4_B_41_a_lifted_decision_reactivates_the_seller_and_is_logged(
    suspended, seller_client, admin, admin_user
):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    response = admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "Compte réactivé."},
        format="json",
    )

    assert response.status_code == 200
    suspended.refresh_from_db()
    assert suspended.status == SellerProfile.Status.APPROVED
    appeal = SuspensionAppeal.objects.get(seller=suspended)
    assert appeal.status == "lifted"
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert "seller.reactivated" in actions
    assert any("appeal" in a for a in actions)


@pytest.mark.django_db
def test_L4_B_42_an_upheld_decision_keeps_the_seller_suspended(suspended, seller_client, admin):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    response = admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "upheld", "response": "Suspension maintenue."},
        format="json",
    )

    assert response.status_code == 200
    suspended.refresh_from_db()
    assert suspended.status == SellerProfile.Status.SUSPENDED
    assert SuspensionAppeal.objects.get(seller=suspended).status == "upheld"


@pytest.mark.django_db
def test_L4_B_43_a_new_appeal_is_possible_after_upheld(suspended, seller_client, admin):
    client = seller_client(suspended)
    client.post(SELLER_URL, {"text": "Je conteste."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "upheld", "response": "Maintenue."},
        format="json",
    )

    second = client.post(SELLER_URL, {"text": "Nouvelle contestation."}, format="json")

    assert second.status_code == 201
    assert second.json()["status"] == "pending"


@pytest.mark.django_db
def test_L4_B_44_responding_without_a_pending_appeal_is_refused(suspended, admin):
    response = admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "Réactivé."},
        format="json",
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_pending_appeal"


@pytest.mark.django_db
def test_L4_B_45_a_response_without_text_is_rejected(suspended, seller_client, admin):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    response = admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": ""},
        format="json",
    )

    assert response.status_code == 400


# --- L4-B-46, L4-B-47 : réservé à l'admin, invisible à l'employé ------------------------------


@pytest.mark.django_db
def test_L4_B_46_an_employee_cannot_answer_an_appeal(suspended, seller_client, staff):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    response = staff.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "Réactivé."},
        format="json",
    )

    assert response.status_code == 403


@pytest.mark.django_db
def test_L4_B_47_an_employee_never_sees_appeals(suspended, seller_client, staff, admin):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    admin_detail = admin.get(f"{ADMIN_URL}/{suspended.public_id}").json()
    admin_dashboard = admin.get("/api/v1/admin/dashboard").json()
    staff_dashboard = staff.get("/api/v1/admin/dashboard").json()

    assert "appeal" in admin_detail
    assert "pending_appeals" in admin_dashboard
    assert "pending_appeals" not in staff_dashboard


# --- L4-B-48 : réactivation directe clôt la contestation (A-9) -------------------------------


@pytest.mark.django_db
def test_L4_B_48_a_direct_reactivation_closes_the_pending_appeal(
    suspended, seller_client, admin_user
):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    reactivate_seller(suspended, admin_user)

    appeal = SuspensionAppeal.objects.get(seller=suspended)
    assert appeal.status == "lifted"
    assert appeal.response


# --- L4-B-49, L4-B-50 : contestations en retard, accueil admin -------------------------------


@pytest.mark.django_db
def test_L4_B_49_an_overdue_appeal_is_flagged(suspended, admin, monkeypatch):
    appeal = submit_appeal(suspended, text="Je conteste.")
    SuspensionAppeal.objects.filter(pk=appeal.pk).update(
        respond_by=timezone.now() - timedelta(days=1)
    )

    detail = admin.get(f"{ADMIN_URL}/{suspended.public_id}").json()
    dashboard = admin.get("/api/v1/admin/dashboard").json()

    assert detail["appeal"]["overdue"] is True
    assert any(row["overdue"] for row in dashboard["pending_appeals"])


@pytest.mark.django_db
def test_L4_B_50_the_admin_todo_list_shows_pending_appeals(
    make_seller, admin_user, admin, seller_client
):
    sellers = []
    for _ in range(3):
        s = make_seller()
        s.status = SellerProfile.Status.APPROVED
        s.reviewed_by = admin_user
        s.reviewed_at = timezone.now()
        s.save()
        s.status = SellerProfile.Status.SUSPENDED
        s.save()
        sellers.append(s)
    seller_client(sellers[0]).post(SELLER_URL, {"text": "a"}, format="json")
    seller_client(sellers[1]).post(SELLER_URL, {"text": "b"}, format="json")
    # sellers[2] : suspendu, sans contestation.

    dashboard = admin.get("/api/v1/admin/dashboard").json()

    seller_ids = {row["seller_id"] for row in dashboard["pending_appeals"]}
    assert seller_ids == {str(sellers[0].public_id), str(sellers[1].public_id)}
    for row in dashboard["pending_appeals"]:
        assert {"seller_id", "full_name", "created_at", "respond_by", "overdue"} <= row.keys()


# --- L4-B-51, L4-B-52 (régression DEC-80) : commissions gelées / libérées --------------------


@pytest.mark.django_db
def test_L4_B_51_commissions_stay_frozen_after_an_upheld_appeal(
    suspended, seller_client, admin, make_order
):
    from apps.commissions.models import Commission
    from apps.commissions.services import CommissionError, create_payout

    suspended.payout_wallet, suspended.payout_phone = "wave", "+221770000001"
    suspended.payout_account_name = "Vendeur test"
    suspended.save()
    commission = Commission.objects.create(
        order=make_order(seller=suspended),
        seller=suspended,
        amount_xof=3_000,
        due_at=timezone.now(),
    )
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "upheld", "response": "Maintenue."},
        format="json",
    )

    with pytest.raises(CommissionError) as error:
        create_payout([commission], admin=suspended.user)

    assert error.value.code == "seller_suspended"
    commission.refresh_from_db()
    assert commission.status == "due"


@pytest.mark.django_db
def test_L4_B_52_reactivation_via_lifted_appeal_unlocks_the_payout(
    suspended, seller_client, admin, make_order, admin_user
):
    from apps.commissions.models import Commission
    from apps.commissions.services import create_payout

    suspended.payout_wallet, suspended.payout_phone = "wave", "+221770000001"
    suspended.payout_account_name = "Vendeur test"
    suspended.save()
    commission = Commission.objects.create(
        order=make_order(seller=suspended),
        seller=suspended,
        amount_xof=3_000,
        due_at=timezone.now(),
    )
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "Réactivé."},
        format="json",
    )

    payout = create_payout([commission], admin=admin_user)

    assert payout.pk is not None


# --- L4-B-53 : isolation, le vendeur ne conteste que pour lui-même ----------------------------


@pytest.mark.django_db
def test_L4_B_53_a_seller_can_only_appeal_for_itself(
    suspended, make_seller, admin_user, seller_client
):
    other = make_seller()
    other.status = SellerProfile.Status.APPROVED
    other.reviewed_by = admin_user
    other.reviewed_at = timezone.now()
    other.save()
    other.status = SellerProfile.Status.SUSPENDED
    other.save()

    response = seller_client(suspended).post(
        SELLER_URL, {"text": "Je conteste.", "seller_id": str(other.public_id)}, format="json"
    )

    assert response.status_code == 201
    appeal = SuspensionAppeal.objects.get()
    assert appeal.seller_id == suspended.pk  # jamais celui du corps de la requête


# --- L4-B-54, L4-B-55 : e-mails ---------------------------------------------------------------


@pytest.mark.django_db
def test_L4_B_54_a_new_appeal_notifies_the_admin(suspended, admin_user, seller_client):
    admin_user.email = "fondateur@example.com"
    admin_user.save()

    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    assert len(mail.outbox) == 1
    sent = mail.outbox[0]
    assert admin_user.email in sent.to
    assert suspended.full_name in sent.body


@pytest.mark.django_db
def test_L4_B_55_the_appeal_response_notifies_the_seller(suspended, seller_client, admin):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")
    mail.outbox.clear()

    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "Votre compte est réactivé."},
        format="json",
    )

    assert len(mail.outbox) == 1
    assert suspended.user.email in mail.outbox[0].to


# --- L4-B-57 : migration des vendeurs déjà suspendus ------------------------------------------


@pytest.mark.django_db
def test_L4_B_57_already_suspended_sellers_keep_reviewed_at_as_suspended_at(
    suspended, seller_client
):
    body = seller_client(suspended).get(SELLER_URL).json()

    assert body["suspended_at"] == suspended.reviewed_at.isoformat()
    assert body["current"] is None


# --- L4-R-04 (non-régression DEC-156) : l'employé reste bloqué sur les actions réservées -----


@pytest.mark.django_db
def test_L4_R_04_an_employee_is_refused_like_other_admin_only_actions(
    suspended, seller_client, staff
):
    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")

    response = staff.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "x"},
        format="json",
    )

    assert response.status_code == 403


# --- Relecture : la fiche vendeur admin suit la même règle que la vue vendeur --------------


@pytest.mark.django_db
def test_admin_detail_appeal_is_empty_for_a_non_suspended_seller(seller, admin_user, admin):
    """Vendeur jamais suspendu : `appeal` doit être `null`, pas une contestation d'un autre
    vendeur ni une erreur."""
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()

    detail = admin.get(f"{ADMIN_URL}/{seller.public_id}").json()

    assert detail["appeal"] is None


@pytest.mark.django_db
def test_admin_detail_appeal_is_empty_after_a_new_suspension_without_a_new_appeal(
    suspended, seller_client, admin, admin_user
):
    """Suspension n°1, contestation « maintenue », puis suspension n°2 (sans nouvelle
    contestation) : la fiche vendeur admin ne doit pas montrer l'ancienne réponse."""
    from apps.accounts.services import suspend_seller

    seller_client(suspended).post(SELLER_URL, {"text": "Je conteste."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "upheld", "response": "Maintenue."},
        format="json",
    )

    reactivate_seller(suspended, admin_user)
    suspended.refresh_from_db()
    suspend_seller(suspended, admin_user, "Nouveau motif, sans rapport")
    suspended.refresh_from_db()

    detail = admin.get(f"{ADMIN_URL}/{suspended.public_id}").json()

    assert detail["appeal"] is None


@pytest.mark.django_db
def test_admin_detail_appeal_shows_the_appeal_of_the_current_suspension_only(
    suspended, seller_client, admin, admin_user
):
    """Après la même suite (maintenue, réactivé, suspendu de nouveau), une NOUVELLE
    contestation sur la suspension en cours doit, elle, apparaître sur la fiche admin."""
    from apps.accounts.services import suspend_seller

    client = seller_client(suspended)
    client.post(SELLER_URL, {"text": "Première contestation."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "upheld", "response": "Maintenue."},
        format="json",
    )
    reactivate_seller(suspended, admin_user)
    suspended.refresh_from_db()
    suspend_seller(suspended, admin_user, "Nouveau motif, sans rapport")
    suspended.refresh_from_db()

    client.post(SELLER_URL, {"text": "Nouvelle contestation, suspension actuelle."}, format="json")

    detail = admin.get(f"{ADMIN_URL}/{suspended.public_id}").json()

    assert detail["appeal"] is not None
    assert detail["appeal"]["text"] == "Nouvelle contestation, suspension actuelle."
    assert detail["appeal"]["status"] == "pending"


# --- Relecture : `current` ne doit jamais remonter la contestation d'une AUTRE suspension ----


@pytest.mark.django_db
def test_current_is_empty_after_a_new_suspension_following_an_upheld_appeal(
    suspended, seller_client, admin, admin_user
):
    """Suspension n°1 : contestation « maintenue ». Suspension n°2 (nouvelle) : `current` doit
    être vide (pas la vieille réponse), et une nouvelle contestation doit être possible."""
    from apps.accounts.services import suspend_seller

    client = seller_client(suspended)
    client.post(SELLER_URL, {"text": "Première contestation."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "upheld", "response": "Maintenue."},
        format="json",
    )

    # Réactivé puis suspendu de nouveau : une suspension sans rapport avec la précédente.
    reactivate_seller(suspended, admin_user)
    suspended.refresh_from_db()
    suspend_seller(suspended, admin_user, "Nouveau motif")
    suspended.refresh_from_db()

    body = client.get(SELLER_URL).json()

    assert body["current"] is None
    assert body["can_appeal"] is True

    second = client.post(SELLER_URL, {"text": "Nouvelle contestation."}, format="json")
    assert second.status_code == 201


@pytest.mark.django_db
def test_current_is_empty_after_a_new_suspension_following_a_lifted_appeal(
    suspended, seller_client, admin, admin_user
):
    """Suspension n°1 : contestation « levée » (réactivation). Suspension n°2 : `current` doit
    être vide, pas l'ancienne réponse « levée »."""
    from apps.accounts.services import suspend_seller

    client = seller_client(suspended)
    client.post(SELLER_URL, {"text": "Je conteste."}, format="json")
    admin.post(
        f"{ADMIN_URL}/{suspended.public_id}/appeal-response",
        {"decision": "lifted", "response": "Compte réactivé."},
        format="json",
    )
    suspended.refresh_from_db()
    assert suspended.status == SellerProfile.Status.APPROVED

    suspend_seller(suspended, admin_user, "Nouveau motif, sans rapport")
    suspended.refresh_from_db()

    body = client.get(SELLER_URL).json()

    assert body["current"] is None
    assert body["can_appeal"] is True
