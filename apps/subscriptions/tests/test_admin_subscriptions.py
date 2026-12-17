"""Activation et prolongation manuelles d'un abonnement par l'admin (DEC-71, SC-39)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.core.working_time import add_months
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.selectors import catalog_access_for


@pytest.fixture
def admin(admin_user):
    client = APIClient()
    client.force_login(admin_user)
    return client


def _url(seller):
    return f"/api/v1/admin/sellers/{seller.public_id}/subscriptions"


def _activate(admin, seller, **overrides):
    body = {
        "level": 2,
        "months": 1,
        "start": "now",
        "method": "wave",
        "reference": "WV-ABO-1",
        **overrides,
    }
    return admin.post(_url(seller), body, format="json")


def test_dec178_admin_options_never_show_a_payment_fee_even_with_moneyfusion_active(
    admin, approved_seller, settings
):
    """DEC-178 : l'activation manuelle par l'admin n'a jamais de frais, même quand MoneyFusion
    est le prestataire actif pour les vendeurs."""
    settings.PAYMENT_PROVIDER = "moneyfusion"
    settings.MONEYFUSION_API_URL = "https://pay.moneyfusion.net/api/v1/marchand-test/money"

    body = admin.get(_url(approved_seller)).json()

    assert body["options"]
    for row in body["options"]:
        assert row["payment_fee_xof"] == 0
        assert row["total_to_pay_xof"] == row["amount_due_xof"]


def test_activating_from_today_opens_the_catalogue_and_logs_everything(
    admin, admin_user, approved_seller
):
    response = _activate(admin, approved_seller, months=2)

    assert response.status_code == 201
    sub = Subscription.objects.get(seller=approved_seller)
    assert sub.price_xof == 2 * 14_900  # prix du niveau 2 × 2 mois, calculé par le serveur
    assert sub.ends_at == add_months(sub.starts_at, 2)
    payment = SubscriptionPayment.objects.get()
    assert (payment.provider, payment.provider_reference, payment.amount_xof) == (
        "manual-wave",
        "WV-ABO-1",
        29_800,
    )
    access = catalog_access_for(approved_seller)
    assert (access.level, access.subscription_state, access.can_order) == (2, "active", True)
    event = AuditEvent.objects.get(action="subscription.activated")
    assert event.actor == admin_user
    assert event.after["amount_xof"] == 29_800 and event.after["reference"] == "WV-ABO-1"
    journal = admin.get(f"/api/v1/admin/sellers/{approved_seller.public_id}/journal").json()
    assert journal[-1]["label"] == "Abonnement activé ou prolongé"


def test_extending_continues_right_after_the_current_period(admin, approved_seller, subscribe):
    now = timezone.now()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=20), ends_at=now + timedelta(days=10)
    )

    _activate(
        admin,
        approved_seller,
        level=1,
        start="after_current",
        reference="OM-2",
        method="orange_money",
    )

    new = Subscription.objects.filter(seller=approved_seller).order_by("-ends_at").first()
    assert new.starts_at == current.ends_at
    current.refresh_from_db()
    assert current.status == "expired"  # un seul « actif » ; l'historique payé est gardé
    assert catalog_access_for(approved_seller).level == 1


def test_I1_after_current_during_grace_still_anchors_on_the_lapsed_due_date(
    admin, approved_seller, subscribe
):
    """I1 (relecture) : pendant la grâce (échéance dépassée, pas encore coupé), « à la suite »
    doit garder le comportement d'avant `periods.py` — démarrer exactement à l'échéance de la
    dernière période payée (même si elle est déjà passée), pas « aujourd'hui »."""
    now = timezone.now()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=32), ends_at=now - timedelta(days=2)
    )

    response = _activate(admin, approved_seller, level=1, start="after_current")

    assert response.status_code == 201
    new = Subscription.objects.filter(seller=approved_seller).order_by("-ends_at").first()
    assert new.starts_at == current.ends_at  # pas `now`
    current.refresh_from_db()
    assert current.status == "expired"


def test_dec145_after_the_cut_there_is_nothing_to_extend(admin, approved_seller, subscribe):
    now = timezone.now()
    subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=36), ends_at=now - timedelta(days=6)
    )

    response = _activate(admin, approved_seller, start="after_current")

    assert response.json()["error"]["code"] == "no_current_period"


def test_nothing_to_extend_without_a_current_period(admin, approved_seller):
    response = _activate(admin, approved_seller, start="after_current")

    assert response.json()["error"]["code"] == "no_current_period"
    assert Subscription.objects.count() == 0


def test_the_same_payment_reference_cannot_be_recorded_twice(admin, approved_seller):
    _activate(admin, approved_seller)

    again = _activate(admin, approved_seller, start="after_current")

    assert again.json()["error"]["code"] == "duplicate_reference"
    assert Subscription.objects.filter(seller=approved_seller).count() == 1
    assert SubscriptionPayment.objects.count() == 1


@pytest.mark.parametrize("overrides", [{"reference": " "}, {"level": 9}, {"months": 13}])
def test_invalid_activation_changes_nothing(admin, approved_seller, overrides):
    response = _activate(admin, approved_seller, **overrides)

    assert response.status_code == 400  # refusé (par la validation ou par le service)
    assert Subscription.objects.count() == 0


def test_history_and_plans_are_listed(admin, approved_seller):
    _activate(admin, approved_seller)

    body = admin.get(_url(approved_seller)).json()
    plans = admin.get("/api/v1/admin/plans").json()

    assert body["current"]["level"] == 2
    payment = body["history"][0]["payments"][0]
    assert payment["reference"] == "WV-ABO-1"
    # DEC-178 : jamais de frais pour une activation manuelle (``fee_xof`` = 0).
    assert (payment["fee_xof"], payment["total_xof"]) == (0, payment["amount_xof"])
    assert [p["level"] for p in plans] == [1, 2, 3, 4]


def test_dec178_admin_history_shows_moneyfusion_fees_when_recorded(admin, approved_seller):
    sub = Subscription.objects.create(
        seller=approved_seller,
        plan_id=1,
        price_xof=9_900,
        status=Subscription.Status.ACTIVE,
        starts_at=timezone.now(),
        ends_at=add_months(timezone.now(), 1),
    )
    SubscriptionPayment.objects.create(
        subscription=sub,
        provider="moneyfusion",
        provider_reference="token-fee",
        amount_xof=9_900,
        fee_xof=307,
        total_xof=10_207,
        status="succeeded",
        paid_at=timezone.now(),
    )

    body = admin.get(_url(approved_seller)).json()

    payment = body["history"][0]["payments"][0]
    assert (payment["amount_xof"], payment["fee_xof"], payment["total_xof"]) == (
        9_900,
        307,
        10_207,
    )


def test_a_seller_cannot_activate_a_subscription(approved_seller, seller_client):
    response = seller_client(approved_seller).post(
        _url(approved_seller),
        {"level": 4, "months": 12, "start": "now", "method": "cash", "reference": "x"},
        format="json",
    )

    assert response.status_code == 403
    assert Subscription.objects.count() == 0


# --- DEC-168 (reprend DEC-130) : montée immédiate au prorata, descente à « after_current » -----


def test_L2_B_10_start_upgrade_pays_only_the_prorated_difference(admin, approved_seller, subscribe):
    now = timezone.now()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )

    response = _activate(admin, approved_seller, level=3, start="upgrade")

    assert response.status_code == 201
    created = Subscription.objects.get(seller=approved_seller, status="active")
    assert 0 < created.price_xof < 19_900  # jamais le prix plein du niveau 3
    assert created.ends_at == current.ends_at  # même échéance
    current.refresh_from_db()
    assert current.status == "replaced"  # absorbée, pas perdue


def test_L2_B_10b_start_upgrade_is_refused_without_a_live_lower_level(admin, approved_seller):
    response = _activate(admin, approved_seller, level=3, start="upgrade")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "no_upgrade"
    assert Subscription.objects.count() == 0


def test_L2_B_11_now_with_a_higher_level_while_one_is_live_is_refused(
    admin, approved_seller, subscribe
):
    subscribe(approved_seller, 1)

    response = _activate(admin, approved_seller, level=3, start="now")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "upgrade_starts_now"
    assert Subscription.objects.filter(seller=approved_seller, status="active").count() == 1


def test_L2_B_11b_now_with_a_lower_level_while_one_is_live_is_refused(
    admin, approved_seller, subscribe
):
    subscribe(approved_seller, 3)

    response = _activate(admin, approved_seller, level=1, start="now")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "downgrade_starts_after_current"
    assert Subscription.objects.filter(seller=approved_seller, status="active").count() == 1


def test_L2_B_11c_after_current_with_a_higher_level_is_refused(admin, approved_seller, subscribe):
    subscribe(approved_seller, 1)

    response = _activate(admin, approved_seller, level=3, start="after_current")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "upgrade_starts_now"


def test_L2_B_12_after_current_at_the_same_level_still_works(admin, approved_seller, subscribe):
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=20), ends_at=now + timedelta(days=10)
    )

    response = _activate(admin, approved_seller, level=2, start="after_current")

    assert response.status_code == 201
    new = Subscription.objects.filter(seller=approved_seller).order_by("-ends_at").first()
    assert new.starts_at == current.ends_at


def test_L2_B_13_a_downgrade_pays_the_full_price_of_the_lower_level_after_the_due_date(
    admin, approved_seller, subscribe
):
    now = timezone.now()
    current = subscribe(
        approved_seller, 4, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )

    response = _activate(admin, approved_seller, level=1, months=1, start="after_current")

    assert response.status_code == 201
    created = Subscription.objects.get(seller=approved_seller, status="active")
    assert created.price_xof == 9_900  # prix plein du niveau 1, jamais un prorata
    assert created.starts_at == current.ends_at
    current.refresh_from_db()
    assert current.status == "expired"  # gardé jusque-là, jamais « replaced » (rien n'est perdu)


# --- Relecture du 12/12 (bloquant 4) : changement de niveau pendant la grâce ---------------------


def test_B4_12_12_after_current_to_a_higher_level_during_grace_is_refused_not_a_crash(
    admin, approved_seller, subscribe
):
    """Avant le correctif, « à la suite » vers un niveau supérieur pendant le délai de grâce
    s'ancrait sur l'échéance déjà passée et provoquait une erreur serveur (``ends_at`` avant
    ``starts_at``). Doit être refusé proprement : un changement de niveau pendant la grâce
    commence aujourd'hui."""
    now = timezone.now()
    subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=32), ends_at=now - timedelta(days=2)
    )

    response = _activate(admin, approved_seller, level=3, start="after_current")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "grace_level_change_starts_now"
    assert Subscription.objects.filter(seller=approved_seller, status="active").count() == 1


def test_B4_12_12_after_current_to_a_lower_level_during_grace_is_also_refused(
    admin, approved_seller, subscribe
):
    now = timezone.now()
    subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=32), ends_at=now - timedelta(days=2)
    )

    response = _activate(admin, approved_seller, level=1, start="after_current")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "grace_level_change_starts_now"


def test_B4_12_12_after_current_at_the_same_level_during_grace_still_works(
    admin, approved_seller, subscribe
):
    """Non-régression (I1) : le renouvellement au même niveau pendant la grâce reste permis."""
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=32), ends_at=now - timedelta(days=2)
    )

    response = _activate(admin, approved_seller, level=2, start="after_current")

    assert response.status_code == 201
    new = Subscription.objects.filter(seller=approved_seller).order_by("-ends_at").first()
    assert new.starts_at == current.ends_at


def test_B4_12_12_a_level_change_during_grace_works_today(admin, approved_seller, subscribe):
    """L'admin corrige en choisissant « Aujourd'hui », comme suggéré par le message d'erreur."""
    now = timezone.now()
    subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=32), ends_at=now - timedelta(days=2)
    )

    response = _activate(admin, approved_seller, level=3, start="now")

    assert response.status_code == 201
    created = Subscription.objects.get(seller=approved_seller, status="active")
    assert created.plan_id == 3


# --- Relecture du 12/12 (bloquant 5) : "Aujourd'hui" au même niveau, période en cours -----------


def test_B5_12_12_now_at_the_same_level_while_one_is_live_is_refused(
    admin, approved_seller, subscribe
):
    """Avant le correctif, « Aujourd'hui » au même niveau pendant que la période en cours est
    encore valable faisait perdre les jours restants (ou payer deux fois la même période)."""
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=20)
    )

    response = _activate(admin, approved_seller, level=2, start="now")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "renewal_starts_after_current"
    current.refresh_from_db()
    assert current.status == "active"  # rien n'est touché
    assert Subscription.objects.filter(seller=approved_seller).count() == 1


def test_B5_12_12_after_current_at_the_same_level_still_works_instead(
    admin, approved_seller, subscribe
):
    now = timezone.now()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=20)
    )

    response = _activate(admin, approved_seller, level=2, start="after_current")

    assert response.status_code == 201
    new = Subscription.objects.filter(seller=approved_seller).order_by("-ends_at").first()
    assert new.starts_at == current.ends_at
