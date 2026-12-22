"""DEC-158 : compte de versement vendeur, en 2 étapes dès qu'un compte existe déjà.

Premier compte (jamais enregistré) : aucun mot de passe, aucun code, aucun blocage de 72 h
(H-1, H-4). Changement d'un compte existant : mot de passe -> code par e-mail -> confirmation
-> remplacement effectif, avec un blocage de 72 h sur les versements. Réglages lus dans
`settings.PAYOUT_CODE_*` (PROPOSITION — NON VALIDÉE, Q-4) : jamais une valeur écrite en dur.
"""

import re

import pytest
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import SellerProfile

CHANGE = "/api/v1/seller/payout-account/change"
RESEND = "/api/v1/seller/payout-account/change/resend"
CONFIRM = "/api/v1/seller/payout-account/change/confirm"
PUT = "/api/v1/seller/payout-account"

PASSWORD = "Mdp-test-123"
EXISTING = {"wallet": "wave", "phone": "+221770000011", "account_name": "Awa Diop"}
NEW = {"wallet": "orange_money", "phone": "+221770000022", "account_name": "Awa D. Diop"}


@pytest.fixture
def approved_seller(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    return seller


@pytest.fixture
def with_existing_account(approved_seller):
    approved_seller.payout_wallet = EXISTING["wallet"]
    approved_seller.payout_phone = EXISTING["phone"]
    approved_seller.payout_account_name = EXISTING["account_name"]
    approved_seller.user.email = "a.diop@gmail.com"
    approved_seller.user.set_password(PASSWORD)
    approved_seller.user.save()
    approved_seller.save()
    return approved_seller


def _client(seller):
    client = APIClient()
    client.force_login(seller.user)
    return client


def _code_from(message) -> str:
    match = re.search(r"\b(\d{6})\b", message.body)
    assert match, "aucun code à 6 chiffres trouvé dans l'e-mail"
    return match.group(1)


# --- L3-B-01 : premier compte, aucun code ni blocage -------------------------------------------


@pytest.mark.django_db
def test_L3_B_01_the_first_account_needs_no_password_nor_code_nor_hold(approved_seller):
    from apps.accounts.selectors import payout_hold_until

    client = _client(approved_seller)

    response = client.put(PUT, EXISTING, format="json")

    assert response.status_code == 200
    approved_seller.refresh_from_db()
    assert approved_seller.payout_changed_at is None
    assert payout_hold_until(approved_seller) is None
    assert mail.outbox == []


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_devsecops_a_two_concurrent_first_time_puts_never_both_succeed(approved_seller):
    """Relecture : sans verrou, deux `PUT` simultanés (ex. double clic, deux appareils) peuvent
    tous les deux lire « aucun compte encore » avant que l'un des deux n'écrive le sien, et
    donc tous les deux réussir — avec un compte final qui dépend de la course. Un seul doit
    réussir, l'autre doit être refusé comme si un compte existait déjà.

    Pour rendre la course déterministe, `save()` est retardé jusqu'à ce que les 2 threads
    l'atteignent (ou 2 s, si l'un des deux reste bloqué par ``select_for_update`` : c'est
    justement le comportement attendu une fois corrigé)."""
    import threading
    from unittest import mock

    from django.db import connection

    from apps.accounts.models import SellerProfile
    from apps.accounts.services import AccountError, set_payout_account

    start_barrier = threading.Barrier(2)
    original_save = SellerProfile.save

    def delayed_save(self, *args, **kwargs):
        import contextlib

        with contextlib.suppress(threading.BrokenBarrierError):
            start_barrier.wait(timeout=2)
        return original_save(self, *args, **kwargs)

    outcomes = []
    lock = threading.Lock()
    bodies = [EXISTING, NEW]

    def attempt(body):
        try:
            fresh = SellerProfile.objects.get(pk=approved_seller.pk)
            set_payout_account(fresh, **body)
            with lock:
                outcomes.append("ok")
        except AccountError as exc:
            with lock:
                outcomes.append(exc.code)
        finally:
            connection.close()

    with mock.patch.object(SellerProfile, "save", delayed_save):
        threads = [threading.Thread(target=attempt, args=(b,)) for b in bodies]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert sorted(outcomes) == ["ok", "payout_change_requires_confirmation"]


# --- L3-B-02 : un compte existant ne peut plus être remplacé par le PUT direct ----------------


@pytest.mark.django_db
def test_L3_B_02_put_is_refused_once_an_account_already_exists(with_existing_account):
    client = _client(with_existing_account)

    response = client.put(PUT, NEW, format="json")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "payout_change_requires_confirmation"
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_phone == EXISTING["phone"]


# --- L3-B-03 : mauvais mot de passe --------------------------------------------------------


@pytest.mark.django_db
def test_L3_B_03_a_wrong_password_sends_nothing(with_existing_account):
    from apps.accounts.models import PayoutAccountChange

    client = _client(with_existing_account)

    response = client.post(CHANGE, {**NEW, "password": "mauvais-mdp"}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_password"
    assert mail.outbox == []
    assert not PayoutAccountChange.objects.exists()


# --- L3-B-04/05 : bon mot de passe -> code -> confirmation -------------------------------------


@pytest.mark.django_db
def test_L3_B_04_the_right_password_sends_a_6_digit_code(with_existing_account):
    from apps.accounts.models import PayoutAccountChange

    client = _client(with_existing_account)

    response = client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")

    assert response.status_code == 202
    body = response.json()
    assert body["changed"] is True
    assert body["email_hint"].endswith("@gmail.com") and body["email_hint"].startswith("a")
    assert len(mail.outbox) == 1
    code = _code_from(mail.outbox[0])
    assert len(code) == 6
    change = PayoutAccountChange.objects.get()
    assert change.code_hash and code not in change.code_hash


@pytest.mark.django_db
def test_e6_a_blank_full_name_greets_without_doubling_bonjour(with_existing_account):
    """E6 (rapport marque, 22/12) : sans prénom, la salutation reste « Bonjour, », jamais
    « Bonjour Bonjour, »."""
    with_existing_account.full_name = ""
    with_existing_account.save()
    client = _client(with_existing_account)

    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")

    assert "Bonjour Bonjour" not in mail.outbox[0].body
    assert "Bonjour," in mail.outbox[0].body


@pytest.mark.django_db
def test_L3_B_05_confirming_with_the_right_code_replaces_the_account(with_existing_account):
    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])

    response = client.post(CONFIRM, {"code": code}, format="json")

    assert response.status_code == 200
    body = response.json()
    assert body["seller"]["payout_hold_until"] is not None
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_wallet == NEW["wallet"]
    assert with_existing_account.payout_phone == NEW["phone"]
    assert with_existing_account.payout_changed_at is not None
    assert len(mail.outbox) == 2  # code, puis alerte
    alert = mail.outbox[1]
    assert "77 ••• •• 22" in alert.body or "••• " in alert.body
    assert NEW["phone"] not in alert.body


# --- Relecture D : échec de l'e-mail d'alerte après confirmation (H-2) ------------------------


@pytest.mark.django_db
def test_relecture_d_an_smtp_failure_on_the_alert_keeps_the_change_and_is_journaled(
    with_existing_account, monkeypatch
):
    """Le changement est déjà confirmé en base avant l'envoi de l'alerte : un échec SMTP de
    cette dernière ne doit jamais défaire le changement (H-2), seulement être journalisé
    (`payout_account.alert_failed`), visible dans le journal du vendeur."""
    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])

    import apps.accounts.services as services_module

    # Le code a déjà été envoyé (ci-dessus, avant ce correctif) : le seul envoi restant
    # pendant `confirm` est l'alerte, qu'on fait échouer ici.
    monkeypatch.setattr(services_module, "send_action_email", lambda **kwargs: False)

    response = client.post(CONFIRM, {"code": code}, format="json")

    assert response.status_code == 200
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_wallet == NEW["wallet"]  # pas défait
    assert with_existing_account.payout_phone == NEW["phone"]
    assert AuditEvent.objects.filter(action="payout_account.alert_failed").exists()


# --- L3-B-06/07/08/09 : codes faux, expiré, rejoué, trop d'essais ------------------------------


@pytest.mark.django_db
def test_L3_B_06_a_wrong_code_decrements_attempts_left(with_existing_account):
    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    real_code = _code_from(mail.outbox[0])
    wrong = "000000" if real_code != "000000" else "111111"

    response = client.post(CONFIRM, {"code": wrong}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_code"
    assert "attempts_left" in response.json()["error"]["details"]
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_phone == EXISTING["phone"]


@pytest.mark.django_db
def test_L3_B_07_an_expired_code_is_refused(with_existing_account, settings):
    from datetime import timedelta
    from unittest import mock

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    later = timezone.now() + timedelta(seconds=settings.PAYOUT_CODE_TTL_SECONDS + 5)

    with mock.patch("django.utils.timezone.now", return_value=later):
        response = client.post(CONFIRM, {"code": code}, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "code_expired"


@pytest.mark.django_db
def test_L3_B_08_a_replayed_confirmation_fails_with_no_pending_change(with_existing_account):
    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    assert client.post(CONFIRM, {"code": code}, format="json").status_code == 200

    replayed = client.post(CONFIRM, {"code": code}, format="json")

    assert replayed.status_code == 404
    assert replayed.json()["error"]["code"] == "no_pending_change"


@pytest.mark.django_db
def test_L3_B_09_too_many_attempts_invalidates_the_request(with_existing_account, settings):
    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    real_code = _code_from(mail.outbox[0])
    wrong = "000000" if real_code != "000000" else "111111"

    last = None
    for _ in range(settings.PAYOUT_CODE_MAX_ATTEMPTS):
        last = client.post(CONFIRM, {"code": wrong}, format="json")

    assert last.status_code == 400
    assert last.json()["error"]["code"] == "too_many_attempts"

    retry_with_real_code = client.post(CONFIRM, {"code": real_code}, format="json")
    assert retry_with_real_code.status_code == 404
    assert retry_with_real_code.json()["error"]["code"] == "no_pending_change"


# --- L3-B-10 : aucun changement réel ------------------------------------------------------


@pytest.mark.django_db
def test_L3_B_10_no_real_change_does_nothing(with_existing_account):
    from apps.accounts.models import PayoutAccountChange

    client = _client(with_existing_account)

    response = client.post(CHANGE, {**EXISTING, "password": PASSWORD}, format="json")

    assert response.status_code == 200
    assert response.json() == {"changed": False}
    assert mail.outbox == []
    assert not PayoutAccountChange.objects.exists()
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_changed_at is None


# --- L3-B-12/13 : vendeur suspendu --------------------------------------------------------


@pytest.mark.django_db
def test_L3_B_12_a_suspended_seller_is_refused_on_all_4_routes(with_existing_account):
    with_existing_account.status = SellerProfile.Status.SUSPENDED
    with_existing_account.save()
    client = _client(with_existing_account)

    assert client.put(PUT, NEW, format="json").status_code == 403
    assert client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json").status_code == 403
    assert client.post(RESEND, {}, format="json").status_code == 403
    assert client.post(CONFIRM, {"code": "000000"}, format="json").status_code == 403


@pytest.mark.django_db
def test_L3_B_13_suspension_between_code_sent_and_confirmation_is_rechecked(
    with_existing_account,
):
    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    with_existing_account.status = SellerProfile.Status.SUSPENDED
    with_existing_account.save()

    response = client.post(CONFIRM, {"code": code}, format="json")

    assert response.status_code == 403
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_phone == EXISTING["phone"]


# --- L3-B-14 : isolation -------------------------------------------------------------------


@pytest.mark.django_db
def test_L3_B_14_seller_a_cannot_confirm_seller_bs_request(with_existing_account, make_seller):
    other = make_seller()
    other.payout_wallet, other.payout_phone, other.payout_account_name = (
        EXISTING["wallet"],
        "+221770000099",
        "Autre",
    )
    # Un e-mail est nécessaire : le code de B doit vraiment partir pour que ce test vérifie
    # l'isolation (A ne peut pas confirmer avec le code de B), pas un envoi manqué.
    other.user.email = "other@example.com"
    other.user.set_password(PASSWORD)
    other.user.save()
    other.save()
    client_a, client_b = _client(with_existing_account), _client(other)
    client_b.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code_for_b = _code_from(mail.outbox[0])

    response = client_a.post(CONFIRM, {"code": code_for_b}, format="json")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "no_pending_change"


# --- L3-B-20/21 : renvoi du code -----------------------------------------------------------


@pytest.mark.django_db
def test_L3_B_20_resending_too_soon_is_refused(with_existing_account):
    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")

    response = client.post(RESEND, {}, format="json")

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "code_resend_too_soon"


@pytest.mark.django_db
def test_L3_B_21_resending_after_the_delay_sends_a_new_code(with_existing_account, settings):
    from datetime import timedelta
    from unittest import mock

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    later = timezone.now() + timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS + 5)

    with mock.patch("django.utils.timezone.now", return_value=later):
        response = client.post(RESEND, {}, format="json")

    assert response.status_code == 202
    assert len(mail.outbox) == 2


# --- L3-B-22/23 : masquage et journal sans code en clair --------------------------------------


@pytest.mark.django_db
def test_L3_B_22_the_phone_number_is_masked_in_the_email_and_the_journal(with_existing_account):
    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    client.post(CONFIRM, {"code": code}, format="json")

    for message in mail.outbox:
        assert NEW["phone"] not in message.body
    for event in AuditEvent.objects.filter(action__startswith="payout_account"):
        assert NEW["phone"] not in str(event.before) + str(event.after)


# --- I2 (relecture) : aucun code interne visible à l'écran ou dans un e-mail (DEC-89) ----------


@pytest.mark.django_db
def test_I2_no_internal_code_appears_in_any_email_sent_to_the_seller(with_existing_account):
    import re

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    client.post(CONFIRM, {"code": code}, format="json")

    assert len(mail.outbox) == 2  # code, puis alerte
    for message in mail.outbox:
        assert not re.search(r"\bDEC-\d+|\bPD-\d+", message.body)


@pytest.mark.django_db
def test_L3_B_23_the_raw_code_is_never_logged(with_existing_account):
    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    client.post(CONFIRM, {"code": code}, format="json")

    for event in AuditEvent.objects.filter(action__startswith="payout_account"):
        assert code not in str(event.before) + str(event.after)


# --- L3-B-25 : comptes déjà enregistrés avant ce lot ne sont pas bloqués -----------------------


@pytest.mark.django_db
def test_L3_B_25_accounts_registered_before_this_lot_are_never_held(with_existing_account):
    from apps.accounts.selectors import payout_hold_until

    with_existing_account.payout_changed_at = None  # état de migration (H-4)

    assert payout_hold_until(with_existing_account) is None


# --- Mineur (relecture) : double demande sérialisée, jamais d'erreur 500 ----------------------


@pytest.mark.django_db
def test_mineur_a_double_request_is_serialized_never_a_500(with_existing_account):
    """`request_payout_change` verrouille le vendeur (``select_for_update``) juste avant
    d'écrire la demande : une double soumission (ex. double clic) se déroule l'une après
    l'autre, jamais en erreur 500 sur la contrainte d'unicité. (La vraie concurrence entre
    deux transactions simultanées demanderait un test à fils séparés, hors de ce plan ; ce
    test vérifie l'absence de crash et qu'il ne reste jamais deux demandes ouvertes.)"""
    from apps.accounts.models import PayoutAccountChange

    client = _client(with_existing_account)

    first = client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    second = client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")

    assert first.status_code in (200, 202)
    assert second.status_code in (200, 202, 429)  # jamais 500
    assert (
        PayoutAccountChange.objects.filter(
            seller=with_existing_account, consumed_at__isnull=True, invalidated_at__isnull=True
        ).count()
        <= 1
    )


# --- Devsecops #2 (relecture) : verrouillage après 5 échecs de mot de passe en 1 h -------------


@pytest.mark.django_db
def test_devsecops_2_password_lockout_after_too_many_failures(with_existing_account, settings):
    client = _client(with_existing_account)

    last = None
    for _ in range(settings.PAYOUT_PASSWORD_MAX_FAILURES):
        last = client.post(CHANGE, {**NEW, "password": "mauvais-mdp"}, format="json")
    assert last.status_code == 400
    assert last.json()["error"]["code"] == "invalid_password"

    # Même avec le bon mot de passe, verrouillé pendant la fenêtre.
    locked = client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")

    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "payout_password_locked"
    assert any("mot de passe" in m.body.lower() for m in mail.outbox)  # alerte envoyée


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_devsecops_2_concurrent_requests_never_exceed_the_failure_cap(approved_seller, settings):
    """Relecture : sans verrou, des requêtes simultanées peuvent toutes lire « pas encore
    verrouillé » avant qu'aucune n'enregistre son échec, et donc dépasser les 5 essais
    (``select_for_update`` doit sérialiser comptage + vérification + enregistrement)."""
    import threading

    from django.db import connection

    from apps.accounts.models import PayoutAccountChange
    from apps.accounts.services import AccountError, request_payout_change

    approved_seller.payout_wallet = EXISTING["wallet"]
    approved_seller.payout_phone = EXISTING["phone"]
    approved_seller.payout_account_name = EXISTING["account_name"]
    approved_seller.user.email = "a.diop@gmail.com"
    approved_seller.user.set_password(PASSWORD)
    approved_seller.user.save()
    approved_seller.save()

    attempts = settings.PAYOUT_PASSWORD_MAX_FAILURES * 3
    barrier = threading.Barrier(attempts)
    outcomes = []
    lock = threading.Lock()

    def attempt():
        from apps.accounts.models import SellerProfile

        try:
            barrier.wait()
            fresh = SellerProfile.objects.get(pk=approved_seller.pk)
            request_payout_change(fresh, password="mauvais-mdp", **NEW)
            with lock:
                outcomes.append("unexpected_success")
        except AccountError as exc:
            with lock:
                outcomes.append(exc.code)
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt) for _ in range(attempts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    from apps.audit.models import AuditEvent

    assert len(outcomes) == attempts
    assert "unexpected_success" not in outcomes
    assert (
        AuditEvent.objects.filter(action="payout_account.password_failed").count()
        == settings.PAYOUT_PASSWORD_MAX_FAILURES
    )
    assert not PayoutAccountChange.objects.exists()


@pytest.mark.django_db
def test_devsecops_2_password_failures_are_journaled_in_base_not_in_cache(with_existing_account):
    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    client.post(CHANGE, {**NEW, "password": "mauvais-mdp"}, format="json")

    assert AuditEvent.objects.filter(action="payout_account.password_failed").exists()


# --- Devsecops #1 (relecture) : plafond global de codes envoyés sur 24 h -----------------------


@pytest.mark.django_db
def test_devsecops_1_at_most_3_codes_sent_in_24h_then_locked(with_existing_account, settings):
    from datetime import timedelta
    from unittest import mock

    from django.utils import timezone

    client = _client(with_existing_account)
    step = timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS + 5)
    t = timezone.now()

    first = client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    assert first.status_code == 202  # code 1/3

    t += step
    with mock.patch("django.utils.timezone.now", return_value=t):
        second = client.post(RESEND, {}, format="json")
    assert second.status_code == 202  # code 2/3

    t += step
    with mock.patch("django.utils.timezone.now", return_value=t):
        third = client.post(RESEND, {}, format="json")
    assert third.status_code == 202  # code 3/3 : le plafond est atteint

    t += step
    with mock.patch("django.utils.timezone.now", return_value=t):
        fourth = client.post(RESEND, {}, format="json")

    assert fourth.status_code == 429
    assert fourth.json()["error"]["code"] == "payout_change_locked"
    assert any("tentatives" in m.body.lower() for m in mail.outbox)  # alerte envoyée


@pytest.mark.django_db
def test_devsecops_1_the_3rd_sent_code_can_still_be_confirmed(with_existing_account, settings):
    """Bug relecture : `confirm` appliquait le plafond « codes envoyés sur 24 h », si bien que
    le 3e code (qui atteint ce plafond) ne pouvait jamais être confirmé. Seul le plafond
    d'échecs doit s'appliquer dans `confirm`."""
    from datetime import timedelta
    from unittest import mock

    from django.utils import timezone

    client = _client(with_existing_account)
    step = timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS + 5)
    t = timezone.now()

    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")  # code 1/3
    t += step
    with mock.patch("django.utils.timezone.now", return_value=t):
        client.post(RESEND, {}, format="json")  # code 2/3
    t += step
    with mock.patch("django.utils.timezone.now", return_value=t):
        client.post(RESEND, {}, format="json")  # code 3/3 : atteint le plafond d'envoi
    code = _code_from(mail.outbox[-1])

    with mock.patch("django.utils.timezone.now", return_value=t):
        response = client.post(CONFIRM, {"code": code}, format="json")

    assert response.status_code == 200
    with_existing_account.refresh_from_db()
    assert with_existing_account.payout_phone == NEW["phone"]


@pytest.mark.django_db
def test_devsecops_1_locked_event_is_journaled_once_per_lockout_episode(
    with_existing_account, settings
):
    """Bug relecture : la déduplication à 1 minute laissait repartir une 2e alerte si les
    appels bloqués étaient espacés de plus d'une minute, bien que ce soit le même
    verrouillage (aucun nouvel événement `locked` depuis le début de l'épisode en cours)."""
    from datetime import timedelta
    from unittest import mock

    from django.utils import timezone

    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    step = timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS + 5)
    t = timezone.now()

    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    for _ in range(2):
        t += step
        with mock.patch("django.utils.timezone.now", return_value=t):
            client.post(RESEND, {}, format="json")
    # Plafond atteint (3 codes) : 2 appels bloqués, espacés de plus d'une minute, dans le
    # même épisode de verrouillage (aucun code supplémentaire envoyé entre les deux).
    for _ in range(2):
        t += timedelta(minutes=5)
        with mock.patch("django.utils.timezone.now", return_value=t):
            locked = client.post(RESEND, {}, format="json")
        assert locked.status_code == 429

    assert AuditEvent.objects.filter(action="payout_account.locked").count() == 1
    assert len([m for m in mail.outbox if "tentatives" in m.body.lower()]) == 1


@pytest.mark.django_db
def test_devsecops_1_repeated_blocked_calls_within_one_episode_journal_a_single_event(
    with_existing_account, settings
):
    """Devsecops (relecture 2/3) : `payout_account.locked` ne doit pas gonfler le journal à
    chaque appel bloqué — au plus un événement (et une alerte) par épisode de verrouillage."""
    from datetime import timedelta
    from unittest import mock

    from django.utils import timezone

    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    step = timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS + 5)
    t = timezone.now()

    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    for _ in range(2):
        t += step
        with mock.patch("django.utils.timezone.now", return_value=t):
            client.post(RESEND, {}, format="json")
    # Plafond atteint (3 codes) : 2 appels bloqués supplémentaires, dans la même minute.
    for _ in range(2):
        t += timedelta(seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=t):
            locked = client.post(RESEND, {}, format="json")
        assert locked.status_code == 429

    assert AuditEvent.objects.filter(action="payout_account.locked").count() == 1
    assert len([m for m in mail.outbox if "tentatives" in m.body.lower()]) == 1


@pytest.mark.django_db
def test_devsecops_1_at_most_10_code_failures_in_24h_then_locked(with_existing_account, settings):
    """Le plafond d'échecs se compte toutes demandes confondues (journal), pas seulement les
    essais d'une seule demande (bornés à ``PAYOUT_CODE_MAX_ATTEMPTS`` par ailleurs)."""
    from datetime import timedelta
    from unittest import mock

    from django.utils import timezone

    from apps.audit.models import AuditEvent

    client = _client(with_existing_account)
    t = timezone.now()
    client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code = _code_from(mail.outbox[0])
    wrong = "000000" if code != "000000" else "111111"

    for _ in range(settings.PAYOUT_CODE_MAX_ATTEMPTS):
        client.post(CONFIRM, {"code": wrong}, format="json")
    assert (
        AuditEvent.objects.filter(action="payout_account.code_failed").count()
        == settings.PAYOUT_CODE_MAX_ATTEMPTS
    )

    # Une deuxième demande (après le délai minimal), puis assez d'échecs pour atteindre le
    # plafond global (10).
    mail.outbox.clear()
    t += timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS + 5)
    with mock.patch("django.utils.timezone.now", return_value=t):
        client.post(CHANGE, {**NEW, "password": PASSWORD}, format="json")
    code2 = _code_from(mail.outbox[0])
    wrong2 = "000000" if code2 != "000000" else "111111"
    for _ in range(settings.PAYOUT_CHANGE_MAX_FAILURES_PER_DAY - settings.PAYOUT_CODE_MAX_ATTEMPTS):
        last = client.post(CONFIRM, {"code": wrong2}, format="json")
    # La dernière de ces tentatives épuise aussi les essais de cette 2e demande (too_many_
    # attempts, propre à cette demande) ; le plafond global (10) n'est contrôlé qu'au tout
    # début de l'appel SUIVANT, une fois les 10 échecs déjà journalisés.
    assert last.json()["error"]["code"] == "too_many_attempts"

    locked = client.post(CONFIRM, {"code": wrong2}, format="json")

    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "payout_change_locked"
