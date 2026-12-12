"""E-mails de rappel d'échéance (DEC-145, DEC-149)."""

from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.core import mail
from django.core.management import call_command

from apps.accounts.models import SellerProfile
from apps.subscriptions.models import RenewalReminderEmail
from apps.subscriptions.reminders import send_renewal_reminders

NOW = datetime(2026, 11, 16, 8, 0, tzinfo=UTC)  # Dakar = UTC


@pytest.fixture(autouse=True)
def _with_email(approved_seller):
    approved_seller.user.email = "vendeur@example.com"
    approved_seller.user.save()


def _sub(subscribe, seller, ends_in):
    return subscribe(seller, 2, starts_at=NOW - timedelta(days=20), ends_at=NOW + ends_in)


@pytest.mark.parametrize(
    ("ends_in", "subject_part"),
    [(timedelta(days=5), "arrive à échéance"), (timedelta(hours=10), "aujourd'hui")],
)
def test_dec149_email_five_days_before_and_on_the_day(
    approved_seller, subscribe, ends_in, subject_part
):
    _sub(subscribe, approved_seller, ends_in)

    assert send_renewal_reminders(NOW) == 1

    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [approved_seller.user.email]
    assert subject_part in message.subject
    assert "/app/abonnement" in message.body


def test_no_email_outside_the_reminder_days(approved_seller, subscribe):
    _sub(subscribe, approved_seller, timedelta(days=6))

    assert send_renewal_reminders(NOW) == 0
    assert mail.outbox == []


def test_running_twice_the_same_day_sends_only_one_email(approved_seller, subscribe):
    _sub(subscribe, approved_seller, timedelta(days=3))

    send_renewal_reminders(NOW)
    send_renewal_reminders(NOW + timedelta(hours=5))
    send_renewal_reminders(NOW + timedelta(days=1))  # toujours « soon » : pas de 2e e-mail

    assert len(mail.outbox) == 1


def test_the_soon_and_today_emails_are_both_sent(approved_seller, subscribe):
    _sub(subscribe, approved_seller, timedelta(days=4, hours=2))

    send_renewal_reminders(NOW)
    send_renewal_reminders(NOW + timedelta(days=4))

    assert [m.subject.endswith("aujourd'hui") for m in mail.outbox] == [False, True]


def test_no_email_during_grace_or_after_the_cut(approved_seller, subscribe):
    subscribe(
        approved_seller, 2, starts_at=NOW - timedelta(days=32), ends_at=NOW - timedelta(days=2)
    )

    assert send_renewal_reminders(NOW) == 0


def test_no_email_without_an_address(approved_seller, subscribe):
    approved_seller.user.email = ""
    approved_seller.user.save()
    _sub(subscribe, approved_seller, timedelta(days=2))

    assert send_renewal_reminders(NOW) == 0


def test_no_email_to_a_suspended_seller(approved_seller, subscribe):
    _sub(subscribe, approved_seller, timedelta(days=2))
    approved_seller.status = SellerProfile.Status.SUSPENDED
    approved_seller.save()

    assert send_renewal_reminders(NOW) == 0


def test_a_failed_send_is_retried_on_the_next_run(approved_seller, subscribe):
    _sub(subscribe, approved_seller, timedelta(days=2))

    with mock.patch("apps.subscriptions.reminders.send_action_email", return_value=False):
        assert send_renewal_reminders(NOW) == 0
    assert not RenewalReminderEmail.objects.exists()

    assert send_renewal_reminders(NOW + timedelta(hours=1)) == 1
    assert RenewalReminderEmail.objects.get().sent is True


def test_management_command(approved_seller, subscribe, capsys):
    _sub(subscribe, approved_seller, timedelta(days=60))  # rien à envoyer

    call_command("send_renewal_reminders")

    assert "0 rappel(s) envoyé(s)." in capsys.readouterr().out


# --- L2-B-17 (DEC-161/165-1) : aucun rappel pour une période remplacée ------------------------


def test_L2_B_17_no_reminder_for_a_replaced_period(approved_seller, subscribe):
    """Une période niveau 1 `replaced`, dont l'échéance tomberait dans la fenêtre de rappel
    (DEC-149), ne doit jamais recevoir de rappel : elle est sortie de l'abonnement réel."""
    replaced = _sub(subscribe, approved_seller, timedelta(days=3))
    replaced.status = "replaced"
    replaced.replaced_at = NOW
    replaced.save(update_fields=["status", "replaced_at"])

    assert send_renewal_reminders(NOW) == 0
    assert mail.outbox == []
