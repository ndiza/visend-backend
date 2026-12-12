"""DEC-168 (reprend DEC-130 ; remplace DEC-161 et le point (1) de DEC-165) : règle unique de
changement de niveau (`apps.subscriptions.periods`).

- Montée : effet immédiat, jusqu'à la même échéance (celle de la période payée la plus
  lointaine, avance comprise) ; seule la différence de prix mensuel pour le temps restant est
  due (prorata, arrondie au franc supérieur). Les périodes payées non terminées de l'ancien
  niveau sont absorbées dans la nouvelle (statut `replaced`), jamais perdues : même durée,
  nouveau niveau.
- Descente : le niveau actuel est gardé jusqu'à la fin de la période payée la plus lointaine ;
  le niveau inférieur démarre alors, pour un mois au prix plein. Rien n'est remplacé ni perdu.
"""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.core.working_time import add_months
from apps.subscriptions.models import SubscriptionPlan
from apps.subscriptions.periods import (
    apply_period,
    plan_period,
    quote,
    upgrade_amount,
    upgrade_amount_for_periods,
)
from apps.subscriptions.selectors import catalog_access_for

NOW = timezone.now


# --- L2-B-01/02 : montée immédiate au prorata, descente différée au prix plein ----------------


@pytest.mark.django_db
def test_L2_B_01_upgrade_starts_now_until_the_same_due_date_at_the_prorated_difference(
    approved_seller, subscribe
):
    now = NOW()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan3 = SubscriptionPlan.objects.get(level=3)

    period = plan_period(approved_seller, plan3, now)

    assert period.kind == "upgrade"
    assert period.starts_at == now
    assert period.ends_at == current.ends_at  # même échéance, pas un mois plein
    assert period.replaces == [current]


@pytest.mark.django_db
def test_L2_B_02_downgrade_starts_at_the_end_of_the_paid_period_at_the_full_price(
    approved_seller, subscribe
):
    now = NOW()
    current = subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=5), ends_at=now + timedelta(days=25)
    )
    plan1 = SubscriptionPlan.objects.get(level=1)

    period = plan_period(approved_seller, plan1, now)

    assert period.kind == "downgrade"
    assert period.starts_at == current.ends_at  # niveau actuel gardé jusque-là
    assert period.ends_at == add_months(current.ends_at, 1)
    assert period.replaces == []  # rien n'est remplacé ni perdu


@pytest.mark.django_db
def test_an_immediate_downgrade_keeps_the_current_level_until_the_due_date(
    approved_seller, subscribe
):
    """DEC-168 : « plus jamais de jours perdus » — le catalogue du niveau actuel reste ouvert
    jusqu'à l'échéance payée, puis bascule au niveau inférieur sans interruption."""
    now = NOW()
    current = subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=5), ends_at=now + timedelta(days=25)
    )
    plan1 = SubscriptionPlan.objects.get(level=1)
    period = plan_period(approved_seller, plan1, now)

    apply_period(approved_seller, plan1, period, price_xof=plan1.price_xof, now=now)

    assert catalog_access_for(approved_seller, now).level == 3
    assert catalog_access_for(approved_seller, current.ends_at - timedelta(seconds=1)).level == 3
    assert catalog_access_for(approved_seller, current.ends_at + timedelta(seconds=1)).level == 1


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


# --- L2-B-05 : une montée absorbe aussi un mois déjà payé d'avance (DEC-168, détail proposition)


@pytest.mark.django_db
def test_L2_B_05_an_upgrade_absorbs_both_the_current_and_the_advance_period(
    approved_seller, subscribe
):
    now = NOW()
    # Données réalistes (comme `services.activate_subscription`/`online._activate`) : la
    # période en cours passe « expired » dès qu'un renouvellement payé en avance est créé ;
    # seule la plus récente (l'avance) reste « active ». Les sélecteurs raisonnent par dates,
    # pas par ce statut (`current_for_planning`) : un seul abonnement « actif » à la fois en
    # base.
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
    assert period.kind == "upgrade"
    assert period.ends_at == advance.ends_at  # la dernière échéance payée, pas celle du jour
    assert {p.pk for p in period.replaces} == {current.pk, advance.pk}

    # Relecture du 12/12 (bloquant 1) : même si les deux périodes absorbées sont au même
    # ancien niveau (même différence de prix), le montant vient du calcul période par période
    # (``upgrade_amount_for_periods``, celui que ``quote`` utilise réellement) — pas d'un
    # calcul à part sur la durée totale, qui n'est pas toujours équivalent (cf. test ci-dessous
    # avec deux niveaux différents, où les deux calculs divergent).
    offer = quote(approved_seller, plan3, now)
    assert offer.kind == "upgrade"
    expected_amount = upgrade_amount_for_periods(plan3.price_xof, [current, advance], now)
    assert offer.amount_due_xof == expected_amount
    assert 0 < expected_amount < plan3.price_xof
    subscription = apply_period(approved_seller, plan3, period, price_xof=expected_amount, now=now)

    current.refresh_from_db()
    advance.refresh_from_db()
    assert current.status == "replaced" and current.replaced_at == now
    assert advance.status == "replaced" and advance.replaced_at == now
    assert subscription.ends_at == advance.ends_at  # même échéance qu'avant la montée
    assert catalog_access_for(approved_seller, now).level == 3
    assert catalog_access_for(approved_seller, advance.ends_at - timedelta(seconds=1)).level == 3
    # Rien n'est perdu : le vendeur paie jusqu'à l'ancienne échéance la plus lointaine, pas un
    # jour de moins ; passé cette échéance et la grâce, il doit renouveler comme n'importe quel
    # abonné (le catalogue affiché reste celui du dernier niveau payé, DEC-73).
    after_grace = catalog_access_for(approved_seller, advance.ends_at + timedelta(days=6))
    assert (after_grace.level, after_grace.can_order) == (3, False)


@pytest.mark.django_db
def test_L2_B_06_downgrade_keeps_both_paid_periods_at_the_old_level_then_switches(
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
    assert period.replaces == []  # rien n'est remplacé : les deux périodes niveau 3 sont gardées
    apply_period(approved_seller, plan1, period, price_xof=plan1.price_xof, now=now)

    current.refresh_from_db()
    advance.refresh_from_db()
    # Comme un renouvellement (DEC-124) : la période active en cours passe « expired » dès que
    # la nouvelle (future) est créée. Aucune des deux périodes niveau 3 n'est « replaced » :
    # rien n'est remplacé ni perdu (DEC-168).
    assert current.status == "expired" and advance.status == "expired"
    assert catalog_access_for(approved_seller, advance.ends_at - timedelta(seconds=1)).level == 3
    assert catalog_access_for(approved_seller, advance.ends_at + timedelta(seconds=1)).level == 1


# --- L2-B-16 : le journal liste les périodes absorbées (montée seulement) ---------------------


@pytest.mark.django_db
def test_L2_B_16_level_changed_is_logged_with_replaced_period_ids(approved_seller, subscribe):
    now = NOW()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan3 = SubscriptionPlan.objects.get(level=3)
    period = plan_period(approved_seller, plan3, now)

    apply_period(approved_seller, plan3, period, price_xof=1_000, now=now)

    event = AuditEvent.objects.get(action="subscription.level_changed")
    assert event.before == {"level": 1, "paid_until": current.ends_at.isoformat()}
    assert current.pk in event.after["replaced"]


# --- Devis : prorata pour une montée, prix plein sinon -----------------------------------------


@pytest.mark.django_db
def test_quote_amount_due_for_a_renewal_or_a_downgrade_is_the_full_monthly_price(
    approved_seller, subscribe
):
    now = NOW()
    subscribe(
        approved_seller, 3, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    for level in (1, 2, 3):
        plan = SubscriptionPlan.objects.get(level=level)
        offer = quote(approved_seller, plan, now)
        assert offer.amount_due_xof == plan.price_xof == offer.monthly_price_xof


@pytest.mark.django_db
def test_quote_amount_due_for_an_upgrade_is_only_the_prorated_difference(
    approved_seller, subscribe
):
    now = NOW()
    current = subscribe(
        approved_seller, 1, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan4 = SubscriptionPlan.objects.get(level=4)
    plan1 = SubscriptionPlan.objects.get(level=1)

    offer = quote(approved_seller, plan4, now)

    expected = upgrade_amount(plan4.price_xof - plan1.price_xof, now, current.ends_at)
    assert 0 < offer.amount_due_xof == expected < plan4.price_xof


@pytest.mark.django_db
def test_quote_ends_at_points_to_the_furthest_paid_period_on_an_upgrade(approved_seller, subscribe):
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

    assert offer.ends_at == advance.ends_at  # la différence est due jusqu'à la dernière avance
    assert offer.starts_at == now  # effet immédiat


@pytest.mark.django_db
def test_quote_starts_at_points_to_the_due_date_for_a_downgrade(approved_seller, subscribe):
    now = NOW()
    current = subscribe(
        approved_seller, 2, starts_at=now - timedelta(days=16), ends_at=now + timedelta(days=14)
    )
    plan1 = SubscriptionPlan.objects.get(level=1)

    offer = quote(approved_seller, plan1, now)

    assert offer.starts_at == current.ends_at
    assert offer.ends_at == add_months(current.ends_at, 1)


# --- Relecture du 12/12 (bloquant 1) : montée au-dessus d'une descente déjà programmée --------


@pytest.mark.django_db
def test_B1_12_12_an_upgrade_absorbing_a_scheduled_downgrade_is_billed_period_by_period(
    approved_seller, subscribe
):
    """Une montée qui absorbe une descente déjà programmée (prix plus bas, pas le même ancien
    niveau) doit facturer la différence propre à CHAQUE période absorbée, pas une seule
    différence sur toute la durée (qui sous-facturerait la période la moins chère). Dates
    choisies pour un calcul exact, sans arrondi caché : 15 jours sur un mois de 30 jours (avril)
    puis un mois plein."""
    now = datetime(2027, 4, 1, tzinfo=UTC)
    current = subscribe(  # Niveau 3, 15 jours restants (avril, 30 jours)
        approved_seller,
        3,
        starts_at=now - timedelta(days=15),
        ends_at=now + timedelta(days=15),  # 2027-04-16
        status="expired",
    )
    scheduled_downgrade = subscribe(  # Niveau 2, déjà programmé à la suite, un mois plein
        approved_seller,
        2,
        starts_at=current.ends_at,
        ends_at=add_months(current.ends_at, 1),  # 2027-05-16
        status="active",
    )
    plan4 = SubscriptionPlan.objects.get(level=4)

    offer = quote(approved_seller, plan4, now)

    # Niveau 3 (15/30 jours restants, diff 24 900-19 900=5 000) : 5 000 * 15/30 = 2 500.
    # Niveau 2 programmé (1 mois plein, diff 24 900-14 900=10 000) : 10 000 exactement.
    assert offer.kind == "upgrade"
    assert offer.amount_due_xof == 12_500
    assert offer.ends_at == scheduled_downgrade.ends_at

    # Non-régression du bug : une seule différence (5 000) sur toute la durée sous-facturait
    # (environ 7 420 au lieu de 12 500) en ignorant le prix plus bas de la période programmée.
    diff = plan4.price_xof - current.plan.price_xof
    naive = upgrade_amount(diff, now, scheduled_downgrade.ends_at)
    assert naive < offer.amount_due_xof

    period = plan_period(approved_seller, plan4, now)
    assert {p.pk for p in period.replaces} == {current.pk, scheduled_downgrade.pk}
    subscription = apply_period(
        approved_seller, plan4, period, price_xof=offer.amount_due_xof, now=now
    )

    current.refresh_from_db()
    scheduled_downgrade.refresh_from_db()
    assert current.status == "replaced"
    assert scheduled_downgrade.status == "replaced"  # absorbée : la descente n'a jamais lieu
    assert subscription.ends_at == scheduled_downgrade.ends_at  # même échéance, rien perdu
    assert catalog_access_for(approved_seller, now).level == 4
    just_before = scheduled_downgrade.ends_at - timedelta(seconds=1)
    assert catalog_access_for(approved_seller, just_before).level == 4
