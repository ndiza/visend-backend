"""DEC-161, DEC-165 (1) : règle unique de changement de niveau (`apps.subscriptions.periods`).

Remplace `apps.subscriptions.proration` : plus de prorata. Toute montée ou descente de
niveau paie le prix plein du nouveau niveau, démarre à la confirmation, et remplace (statut
`replaced`) toutes les périodes payées non terminées de l'ancien niveau — y compris un mois
déjà payé d'avance (QB-1, tranchée par DEC-165-1, option (a)).
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.core.working_time import add_months
from apps.subscriptions.models import SubscriptionPlan
from apps.subscriptions.periods import apply_period, plan_period, quote
from apps.subscriptions.selectors import catalog_access_for

NOW = timezone.now


# --- L2-B-01/02 : montée et descente démarrent à `now`, durent 1 mois -------------------------


@pytest.mark.django_db
def test_L2_B_01_upgrade_starts_now_and_lasts_one_month(approved_seller, subscribe):
    now = NOW()
    subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan3 = SubscriptionPlan.objects.get(level=3)

    period = plan_period(approved_seller, plan3, now)

    assert period.kind == "upgrade"
    assert period.starts_at == now
    assert period.ends_at == add_months(now, 1)


@pytest.mark.django_db
def test_L2_B_02_downgrade_starts_now_at_full_price(approved_seller, subscribe):
    now = NOW()
    subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=5), ends_at=now + timedelta(days=25)
    )
    plan1 = SubscriptionPlan.objects.get(level=1)

    period = plan_period(approved_seller, plan1, now)

    assert period.kind == "downgrade"
    assert period.starts_at == now
    assert period.ends_at == add_months(now, 1)


# --- L2-B-03 : renouvellement au même niveau s'enchaîne (DEC-124, inchangé) --------------------


@pytest.mark.django_db
def test_L2_B_03_renewal_at_the_same_level_chains_after_the_current_period(
    approved_seller, subscribe
):
    now = NOW()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan2 = SubscriptionPlan.objects.get(level=2)

    period = plan_period(approved_seller, plan2, now)

    assert period.kind == "renew"
    assert period.starts_at == current.ends_at
    assert period.replaces == []


# --- L2-B-04 : vendeur coupé démarre à `now`, quel que soit le niveau -------------------------


@pytest.mark.django_db
def test_L2_B_04_a_cut_off_seller_always_starts_now(approved_seller, subscribe):
    now = NOW()
    subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=40), ends_at=now - timedelta(days=6)
    )
    plan2 = SubscriptionPlan.objects.get(level=2)

    period = plan_period(approved_seller, plan2, now)

    assert period.kind == "new"
    assert period.starts_at == now


# --- L2-B-05/06 : un mois payé d'avance au même niveau est aussi remplacé (DEC-165-1) ----------


@pytest.mark.django_db
def test_L2_B_05_upgrade_replaces_both_the_current_and_the_advance_period(
    approved_seller, subscribe, admin_user
):
    now = NOW()
    # Données réalistes (comme `services.activate_subscription`/`online._activate`) : la
    # période en cours passe « expired » dès qu'un renouvellement payé en avance est créé ;
    # seule la plus récente (l'avance) reste « active ». Les sélecteurs raisonnent par dates,
    # pas par ce statut (`live_subscription`) : un seul abonnement « actif » à la fois en base.
    current = subscribe(
        approved_seller,
        1,
        starts_at=now - timedelta(days=16),
        ends_at=now + timedelta(days=14),
        status="expired",
    )
    advance = subscribe(
        approved_seller,
        1,
        starts_at=current.ends_at,
        ends_at=add_months(current.ends_at, 1),
        status="active",
    )
    plan3 = SubscriptionPlan.objects.get(level=3)

    period = plan_period(approved_seller, plan3, now)
    assert {p.pk for p in period.replaces} == {current.pk, advance.pk}

    apply_period(approved_seller, plan3, period, price_xof=plan3.price_xof, now=now)

    current.refresh_from_db()
    advance.refresh_from_db()
    assert current.status == "replaced" and current.replaced_at == now
    assert advance.status == "replaced" and advance.replaced_at == now
    assert catalog_access_for(approved_seller, current.ends_at).level == 3
    assert catalog_access_for(approved_seller, current.ends_at + timedelta(days=1)).level == 3


@pytest.mark.django_db
def test_L2_B_06_downgrade_replaces_both_periods_and_never_returns_to_the_old_level(
    approved_seller, subscribe
):
    now = NOW()
    # Même état réaliste que L2-B-05 : la période en cours est « expired », l'avance « active ».
    current = subscribe(
        approved_seller,
        3,
        starts_at=now - timedelta(days=5),
        ends_at=now + timedelta(days=25),
        status="expired",
    )
    advance = subscribe(
        approved_seller,
        3,
        starts_at=current.ends_at,
        ends_at=add_months(current.ends_at, 1),
        status="active",
    )
    plan1 = SubscriptionPlan.objects.get(level=1)

    period = plan_period(approved_seller, plan1, now)
    apply_period(approved_seller, plan1, period, price_xof=plan1.price_xof, now=now)

    current.refresh_from_db()
    advance.refresh_from_db()
    assert current.status == "replaced" and advance.status == "replaced"
    assert catalog_access_for(approved_seller, advance.ends_at + timedelta(days=1)).level == 1


# --- L2-B-16 : le journal liste les périodes remplacées ----------------------------------------


@pytest.mark.django_db
def test_L2_B_16_level_changed_is_logged_with_replaced_period_ids(approved_seller, subscribe):
    now = NOW()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan3 = SubscriptionPlan.objects.get(level=3)
    period = plan_period(approved_seller, plan3, now)

    apply_period(approved_seller, plan3, period, price_xof=plan3.price_xof, now=now)

    event = AuditEvent.objects.get(action="subscription.level_changed")
    assert event.before == {"level": 1, "paid_until": current.ends_at.isoformat()}
    assert current.pk in event.after["replaced"]


# --- Devis : plus de prorata, toujours le prix plein -------------------------------------------


@pytest.mark.django_db
def test_quote_amount_due_is_always_the_full_monthly_price(approved_seller, subscribe):
    now = NOW()
    subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    for level in (1, 2, 3, 4):
        plan = SubscriptionPlan.objects.get(level=level)
        offer = quote(approved_seller, plan, now)
        assert offer.amount_due_xof == plan.price_xof == offer.monthly_price_xof


@pytest.mark.django_db
def test_quote_lost_until_points_to_the_furthest_paid_period_on_a_level_change(
    approved_seller, subscribe
):
    now = NOW()
    # Même état réaliste que L2-B-05/06 : un seul abonnement « actif » à la fois en base.
    current = subscribe(
        approved_seller,
        1,
        starts_at=now - timedelta(days=16),
        ends_at=now + timedelta(days=14),
        status="expired",
    )
    advance = subscribe(
        approved_seller,
        1,
        starts_at=current.ends_at,
        ends_at=add_months(current.ends_at, 1),
        status="active",
    )
    plan3 = SubscriptionPlan.objects.get(level=3)

    offer = quote(approved_seller, plan3, now)

    assert offer.lost_until == advance.ends_at


@pytest.mark.django_db
def test_quote_lost_until_is_null_for_a_renewal(approved_seller, subscribe):
    now = NOW()
    subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan2 = SubscriptionPlan.objects.get(level=2)

    offer = quote(approved_seller, plan2, now)

    assert offer.lost_until is None
