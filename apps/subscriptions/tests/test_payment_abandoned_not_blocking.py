"""DEC-182 (remplace DEC-166) : un paiement d'abonnement abandonné ne bloque jamais, côté
vendeur comme côté admin. Le filet de sécurité existant (``_quote_is_stale``) reste le seul
rempart : un ancien paiement abandonné qui finit par être payé est activé s'il correspond
encore à la situation (ex. renouvellement au même niveau, mois enchaîné), sinon mis de côté
pour l'admin."""

import pytest
from django.core import mail

from apps.audit.models import AuditEvent
from apps.core.working_time import add_months
from apps.subscriptions.models import Subscription, SubscriptionPayment
from apps.subscriptions.selectors import catalog_access_for
from apps.subscriptions.services import activate_subscription
from apps.subscriptions.tests.test_saspay_payment import CHECKOUT, SYNC, gateway  # noqa: F401


def _pay(fake_gateway, reference):
    fake_gateway["sessions"][reference] = {"status": "PAID", "transaction_status": "SUCCESS"}


@pytest.mark.django_db
def test_dec182_three_abandoned_checkouts_then_a_fourth_paid_one_activates_without_error(
    approved_seller,
    seller_client,
    gateway,  # noqa: F811
):
    client = seller_client(approved_seller)

    # Trois ouvertures de paiement, jamais payées : aucune n'est refusée.
    for _ in range(3):
        assert client.post(CHECKOUT, {"level": 1}, format="json").status_code == 201
    fourth = client.post(CHECKOUT, {"level": 1}, format="json")
    assert fourth.status_code == 201
    assert SubscriptionPayment.objects.filter(subscription__seller=approved_seller).count() == 4

    fourth_payment = SubscriptionPayment.objects.order_by("created_at").last()
    _pay(gateway, fourth_payment.provider_reference)

    assert client.post(SYNC).status_code == 204

    fourth_payment.refresh_from_db()
    assert fourth_payment.status == "succeeded"
    access = catalog_access_for(approved_seller)
    assert (access.subscription_state, access.level) == ("active", 1)
    # Les trois autres restent simplement en attente, sans erreur ni effet.
    assert (
        SubscriptionPayment.objects.filter(
            subscription__seller=approved_seller, status="pending"
        ).count()
        == 3
    )


@pytest.mark.django_db
def test_dec182_two_old_renewal_payments_both_finally_paid_chain_two_months(
    approved_seller,
    subscribe,
    seller_client,
    gateway,  # noqa: F811
):
    current = subscribe(approved_seller, 2)
    original_ends_at = current.ends_at
    client = seller_client(approved_seller)

    assert client.post(CHECKOUT, {"level": 2}, format="json").status_code == 201
    assert client.post(CHECKOUT, {"level": 2}, format="json").status_code == 201
    first, second = SubscriptionPayment.objects.order_by("created_at")
    assert first.amount_xof == second.amount_xof  # même niveau, même prix plein

    _pay(gateway, first.provider_reference)
    _pay(gateway, second.provider_reference)
    assert client.post(SYNC).status_code == 204

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == "succeeded"
    assert second.status == "succeeded"  # les deux paiements sont encaissés, aucun perdu
    assert not AuditEvent.objects.filter(action="subscription.quote_stale_cancelled").exists()

    active = Subscription.objects.get(seller=approved_seller, status="active")
    assert active.ends_at == add_months(original_ends_at, 2)  # deux mois enchaînés
    assert (
        Subscription.objects.filter(seller=approved_seller, status="expired").count() == 2
    )  # la période initiale, puis le premier renouvellement


@pytest.mark.django_db
def test_dec182_an_old_upgrade_payment_paid_after_another_upgrade_already_active_is_set_aside(
    approved_seller,
    subscribe,
    seller_client,
    admin_user,
    gateway,  # noqa: F811
):
    approved_seller.user.email = "awa@example.com"
    approved_seller.user.save()
    admin_user.email = "admin@example.com"
    admin_user.save()
    subscribe(approved_seller, 2)
    client = seller_client(approved_seller)

    # Le vendeur ouvre un paiement de montée au niveau 3, mais ne le paie pas tout de suite.
    assert client.post(CHECKOUT, {"level": 3}, format="json").status_code == 201
    pending_payment = SubscriptionPayment.objects.get()
    pending_subscription = pending_payment.subscription
    assert pending_subscription.quoted_kind == "upgrade"

    # Entre-temps, une autre montée (niveau 4) est activée à la main par l'admin.
    activated = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=4,
        months=1,
        start="upgrade",
        method="wave",
        reference="WV-UPGRADE-4",
    )
    assert activated.status == "active" and activated.plan_id == 4

    # Le vieux paiement abandonné de montée au niveau 3 finit par être payé.
    _pay(gateway, pending_payment.provider_reference)
    assert client.post(SYNC).status_code == 204

    pending_payment.refresh_from_db()
    pending_subscription.refresh_from_db()
    assert pending_payment.status == "succeeded"  # l'argent est pris
    assert pending_subscription.status == "cancelled"  # rien n'est activé à sa place
    assert AuditEvent.objects.filter(action="subscription.quote_stale_cancelled").exists()
    assert catalog_access_for(approved_seller).level == 4  # la montée au niveau 4 n'est pas défaite

    assert len(mail.outbox) == 2
    admin_mail = next(m for m in mail.outbox if m.to == ["admin@example.com"])
    seller_mail = next(m for m in mail.outbox if m.to == ["awa@example.com"])
    assert str(pending_payment.amount_xof) in admin_mail.body
    assert "régulariser" in admin_mail.body.lower()
    assert "reçu" in seller_mail.body.lower()


@pytest.mark.django_db
def test_dec182_admin_activation_is_accepted_while_an_online_payment_is_pending(
    approved_seller,
    seller_client,
    admin_user,
    gateway,  # noqa: F811
):
    client = seller_client(approved_seller)
    assert client.post(CHECKOUT, {"level": 2}, format="json").status_code == 201
    assert SubscriptionPayment.objects.filter(status="pending").exists()

    activated = activate_subscription(
        approved_seller,
        admin=admin_user,
        level=1,
        months=1,
        start="now",
        method="cash",
        reference="CASH-1",
    )

    assert activated.status == "active" and activated.plan_id == 1
