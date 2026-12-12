"""DEC-158 : blocage des versements vers un compte de versement modifié il y a moins de 72 h.

`create_payout` refuse si `payout_hold_until(seller, now)` tombe dans le futur. Le versement
garde ses coordonnées figées à sa validation : un changement de compte après coup n'annule
jamais rétroactivement un versement déjà validé (Q-3), mais l'avertit (`account_changed_after_
approval`).
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.commissions.models import Commission, Payout
from apps.commissions.services import CommissionError, create_payout


def _admin_context(admin_user) -> dict:
    """Contexte de serializer qui identifie un admin (devsecops #3 : numéro démasqué
    seulement pour ce rôle, même sans passer par une vraie requête DRF)."""
    from types import SimpleNamespace

    return {"request": SimpleNamespace(user=admin_user)}


@pytest.fixture
def approved_seller(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    return seller


@pytest.fixture
def with_payout_account(approved_seller):
    approved_seller.payout_wallet = "wave"
    approved_seller.payout_phone = "+221770000001"
    approved_seller.payout_account_name = "Awa Diop"
    approved_seller.save()
    return approved_seller


def _due_commission(make_order, seller, amount=3_000):
    return Commission.objects.create(
        order=make_order(seller=seller), seller=seller, amount_xof=amount, due_at=timezone.now()
    )


# --- L3-B-15/16 -------------------------------------------------------------------------------


@pytest.mark.django_db
def test_L3_B_15_a_payout_is_refused_if_the_account_changed_less_than_72h_ago(
    with_payout_account, make_order, admin_user
):
    with_payout_account.payout_changed_at = timezone.now() - timedelta(hours=71, minutes=59)
    with_payout_account.save()
    commission = _due_commission(make_order, with_payout_account)

    with pytest.raises(CommissionError) as error:
        create_payout([commission], admin=admin_user)

    assert error.value.code == "payout_account_recent_change"
    assert not Payout.objects.exists()
    commission.refresh_from_db()
    assert commission.status == "due"


@pytest.mark.django_db
def test_L3_B_16_a_payout_is_accepted_once_72h_have_passed(
    with_payout_account, make_order, admin_user
):
    with_payout_account.payout_changed_at = timezone.now() - timedelta(hours=72, minutes=1)
    with_payout_account.save()
    commission = _due_commission(make_order, with_payout_account)

    payout = create_payout([commission], admin=admin_user)

    assert payout.pk is not None


@pytest.mark.django_db
def test_L3_B_15_complement_a_payout_is_accepted_without_any_recorded_change(
    with_payout_account, make_order, admin_user
):
    """H-4 : `payout_changed_at` vide (compte déjà enregistré avant ce lot) n'est jamais bloqué."""
    commission = _due_commission(make_order, with_payout_account)

    payout = create_payout([commission], admin=admin_user)

    assert payout.pk is not None


# --- L3-B-17 : versement déjà validé avant le changement --------------------------------------


@pytest.mark.django_db
def test_L3_B_17_a_payout_approved_before_the_change_is_flagged_but_not_blocked_retroactively(
    with_payout_account, make_order, admin_user
):
    from apps.commissions.api.views import PayoutSerializer

    commission = _due_commission(make_order, with_payout_account)
    payout = create_payout([commission], admin=admin_user)

    with_payout_account.payout_changed_at = timezone.now()
    with_payout_account.save()

    # Relecture (N+1) : `account_changed_after_approval` lit `payout.seller.payout_changed_at`
    # (chargé par `select_related`, comme le fait la vue liste) plutôt que de reinterroger la
    # base ligne par ligne ; on reproduit donc ici la même requête fraîche que la vue.
    payout = Payout.objects.select_related("seller").get(pk=payout.pk)
    data = PayoutSerializer(payout, context=_admin_context(admin_user)).data

    assert data["account_changed_after_approval"] is True
    assert payout.status == "pending"  # pas bloqué rétroactivement


# --- I-mineur (relecture) : le nom du titulaire est figé avec le numéro -----------------------


@pytest.mark.django_db
def test_i_mineur_the_account_holder_name_is_frozen_with_the_phone_number(
    with_payout_account, make_order, admin_user
):
    from apps.commissions.api.views import PayoutSerializer

    commission = _due_commission(make_order, with_payout_account)
    payout = create_payout([commission], admin=admin_user)
    assert payout.payout_account_name == "Awa Diop"

    # Le vendeur change complètement de compte après la validation du versement.
    with_payout_account.payout_account_name = "Un autre nom"
    with_payout_account.payout_phone = "+221770000099"
    with_payout_account.save()

    data = PayoutSerializer(payout, context=_admin_context(admin_user)).data

    assert data["seller"]["account_name"] == "Awa Diop"  # le nom figé, pas le nom actuel
    assert data["payout_phone"] == "+221770000001"  # le numéro figé (admin, non masqué)


# --- Devsecops #3 (relecture) : numéro masqué côté vendeur, complet côté admin ------------------


@pytest.mark.django_db
def test_devsecops_3_the_seller_sees_a_masked_phone_but_the_admin_sees_the_full_number(
    with_payout_account, make_order, admin_user, seller_client
):
    from rest_framework.test import APIClient

    commission = _due_commission(make_order, with_payout_account)
    create_payout([commission], admin=admin_user)
    admin_client = APIClient()
    admin_client.force_login(admin_user)

    seller_body = seller_client(with_payout_account).get("/api/v1/seller/payouts").json()
    admin_body = admin_client.get("/api/v1/admin/payouts").json()

    seller_phone = seller_body["results"][0]["payout_phone"]
    admin_phone = admin_body["results"][0]["payout_phone"]
    assert seller_phone != "+221770000001" and "•" in seller_phone
    assert admin_phone == "+221770000001"


@pytest.mark.django_db
def test_devsecops_3_bis_the_full_number_is_hidden_by_default_without_a_request_in_context(
    with_payout_account, make_order, admin_user
):
    """Relecture de code : un appel interne (pas de `request` dans le contexte, ex. tâche de
    fond) doit masquer par défaut, pas montrer le numéro complet. Seul le rôle admin, identifié
    explicitement, démasque."""
    from apps.commissions.api.views import PayoutSerializer

    commission = _due_commission(make_order, with_payout_account)
    payout = create_payout([commission], admin=admin_user)

    data = PayoutSerializer(payout).data

    assert data["payout_phone"] != "+221770000001"
    assert "•" in data["payout_phone"]


@pytest.mark.django_db
def test_devsecops_3_bis_admin_endpoints_still_show_the_full_number(
    with_payout_account, make_order, admin_user
):
    """Les actions admin (créer, succès, échec) passent bien le contexte de la requête : le
    masquage par défaut ne doit pas priver l'admin du numéro complet (virement manuel)."""
    from rest_framework.test import APIClient

    commission = _due_commission(make_order, with_payout_account)
    admin_client = APIClient()
    admin_client.force_login(admin_user)

    created = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.pk]}, format="json"
    )
    assert created.json()["payout_phone"] == "+221770000001"

    payout_id = created.json()["id"]
    succeeded = admin_client.post(
        f"/api/v1/admin/payouts/{payout_id}/succeeded",
        {"provider_reference": "REF-1"},
        format="json",
    )
    assert succeeded.json()["payout_phone"] == "+221770000001"


@pytest.mark.django_db
def test_devsecops_3_bis_admin_failed_action_still_shows_the_full_number(
    with_payout_account, make_order, admin_user
):
    """Même contrôle pour l'action « échec » (un seul versement par jour et par vendeur :
    test séparé de la création suivie d'un succès)."""
    from rest_framework.test import APIClient

    commission = _due_commission(make_order, with_payout_account)
    admin_client = APIClient()
    admin_client.force_login(admin_user)
    created = admin_client.post(
        "/api/v1/admin/payouts", {"commission_ids": [commission.pk]}, format="json"
    )
    failed = admin_client.post(f"/api/v1/admin/payouts/{created.json()['id']}/failed")

    assert failed.status_code == 200
    assert failed.json()["payout_phone"] == "+221770000001"


@pytest.mark.django_db
def test_devsecops_3_bis_commission_serializer_masks_the_sellers_own_number(
    with_payout_account, make_order, admin_user, seller_client
):
    """`CommissionSerializer.seller.payout.phone` suit la même règle que `PayoutSerializer` :
    masqué côté vendeur, complet côté admin."""
    from rest_framework.test import APIClient

    _due_commission(make_order, with_payout_account)
    admin_client = APIClient()
    admin_client.force_login(admin_user)

    seller_body = seller_client(with_payout_account).get("/api/v1/seller/commissions").json()
    admin_body = admin_client.get("/api/v1/admin/commissions").json()

    seller_phone = seller_body["results"][0]["seller"]["payout"]["phone"]
    admin_phone = admin_body["results"][0]["seller"]["payout"]["phone"]
    assert seller_phone != "+221770000001" and "•" in seller_phone
    assert admin_phone == "+221770000001"


# --- Mineur (relecture 2/3) : migration 0005, recopie du titulaire sur les versements ouverts --


@pytest.mark.django_db
def test_mineur_the_migration_copies_the_account_holder_onto_open_payouts(
    with_payout_account, make_order, admin_user
):
    import importlib

    module = importlib.import_module("apps.commissions.migrations.0005_payout_account_name")

    commission = _due_commission(make_order, with_payout_account)
    pending_payout = create_payout([commission], admin=admin_user)
    # Simule l'état d'avant ce lot : champ jamais renseigné.
    Payout.objects.filter(pk=pending_payout.pk).update(payout_account_name="")
    # Un versement déjà clôturé (créé directement : la règle « un par jour » ne permet pas
    # d'en passer un second par `create_payout` le même jour pour ce vendeur).
    succeeded_payout = Payout.objects.create(
        seller=with_payout_account,
        amount_xof=1_000,
        provider="manual",
        payout_wallet=with_payout_account.payout_wallet,
        payout_phone=with_payout_account.payout_phone,
        payout_account_name="",
        status="succeeded",
        approved_by=admin_user,
    )

    class _AppsShim:
        def get_model(self, app_label, model_name):
            assert app_label == "commissions"
            assert model_name == "Payout"
            return Payout

    module.copy_account_name_to_open_payouts(apps=_AppsShim(), schema_editor=None)

    pending_payout.refresh_from_db()
    succeeded_payout.refresh_from_db()
    assert pending_payout.payout_account_name == "Awa Diop"  # ouvert : recopié
    assert succeeded_payout.payout_account_name == ""  # déjà clôturé : laissé vide


@pytest.mark.django_db
def test_mineur_the_serializer_falls_back_to_the_current_name_if_never_copied(
    with_payout_account, make_order, admin_user
):
    from apps.commissions.api.views import PayoutSerializer

    commission = _due_commission(make_order, with_payout_account)
    payout = create_payout([commission], admin=admin_user)
    Payout.objects.filter(pk=payout.pk).update(payout_account_name="")
    payout.refresh_from_db()

    data = PayoutSerializer(payout).data

    assert data["seller"]["account_name"] == "Awa Diop"


# --- Relecture (B) : N+1 sur account_changed_after_approval --------------------------------


def _extra_seller_lookups(captured_queries) -> int:
    """Nombre de requêtes qui relisent `SellerProfile` ligne par ligne (`WHERE ... id = ...`),
    en plus de la jointure `select_related("seller")` déjà incluse dans la requête de liste
    (celle-ci contient aussi "accounts_sellerprofile", mais comme JOIN, jamais seule après
    un WHERE sur son id)."""
    import re

    pattern = re.compile(r'FROM "accounts_sellerprofile"\s+WHERE "accounts_sellerprofile"\."id"')
    return sum(1 for q in captured_queries if pattern.search(q["sql"]))


@pytest.mark.django_db
def test_relecture_b_no_extra_query_per_row_for_account_changed_after_approval(
    make_seller, make_order, admin_user, django_assert_max_num_queries
):
    """`get_account_changed_after_approval` relisait `SellerProfile` en base pour chaque ligne
    (une requête par versement) alors que `select_related("seller")` charge déjà le profil
    dans la requête de liste : N+1 à corriger en lisant `p.seller.payout_changed_at`."""
    from rest_framework.test import APIClient

    for n in range(3):
        s = make_seller()
        s.status = SellerProfile.Status.APPROVED
        s.reviewed_by = admin_user
        s.reviewed_at = timezone.now()
        s.payout_wallet = "wave"
        s.payout_phone = f"+22177000{n:04d}"
        s.payout_account_name = f"Vendeur {n}"
        s.save()
        commission = Commission.objects.create(
            order=make_order(seller=s), seller=s, amount_xof=3_000, due_at=timezone.now()
        )
        create_payout([commission], admin=admin_user)

    admin_client = APIClient()
    admin_client.force_login(admin_user)

    with django_assert_max_num_queries(50) as counted:
        response = admin_client.get("/api/v1/admin/payouts")

    assert response.status_code == 200
    assert len(response.json()["results"]) == 3
    assert _extra_seller_lookups(counted.captured_queries) == 0
