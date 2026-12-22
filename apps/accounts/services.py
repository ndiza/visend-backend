"""Inscription et accès des vendeurs (DEC-116, qui remplace en partie DEC-75 et DEC-87).

Règles appliquées :
- Une inscription publique crée TOUJOURS un e-commerçant, jamais un admin (CLAUDE.md).
- L'e-mail sert d'identifiant de connexion ; il est confirmé par un lien (sans bloquer).
- Le compte est actif tout de suite : pas de pièce d'identité ni de validation par l'admin.
- Le compte Wave ou Orange Money se renseigne plus tard, avant le premier versement.
- Mot de passe oublié : lien envoyé par e-mail, valable une fois et pour une durée limitée.
- Les fonctions SMS et pièces d'identité restent pour les anciens comptes et un usage futur.
"""

import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from apps.accounts.models import PayoutAccountChange, PhoneVerification, SellerProfile
from apps.accounts.selectors import (
    PAYOUT_ACCOUNT_HOLD,
    payout_change_window_locked_until,
    payout_password_locked_until,
)
from apps.audit.services import record
from apps.core.file_signatures import looks_like_image
from apps.core.masking import mask_phone
from apps.integrations.email import send_action_email
from apps.integrations.sms import get_sms_sender

# Types et taille acceptés pour la photo de la CNI : PROPOSITION — NON VALIDÉE
# (alignés sur les images produits, DEC-40). Le type réel est vérifié par l'API.
ID_DOCUMENT_EXTENSIONS = ("jpg", "jpeg", "png", "webp")
ID_DOCUMENT_MAX_BYTES = 10 * 1024 * 1024


class AccountError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def normalize_phone(raw: str) -> str:
    """« 77 000 00 01 », « +221 77-000-00-01 » → « +221770000001 ». Format E.164 exigé sinon."""
    digits = re.sub(r"[\s.\-()]", "", raw or "")
    if re.fullmatch(r"7\d{8}", digits):  # numéro mobile sénégalais sans indicatif
        digits = "+221" + digits
    elif re.fullmatch(r"00\d{8,15}", digits):
        digits = "+" + digits[2:]
    if not re.fullmatch(r"\+\d{8,15}", digits):
        raise AccountError("invalid_phone", "Numéro de téléphone invalide.")
    return digits


def _hash_code(seller_id: int, code: str) -> str:
    return salted_hmac("visend.phone-code", f"{seller_id}:{code}").hexdigest()


def normalize_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise AccountError("invalid_email", "Adresse e-mail invalide.") from exc
    return email


def register_seller(
    *, full_name: str, email: str, phone: str, password: str, accept_terms: bool
) -> SellerProfile:
    """DEC-116 : nom, e-mail, téléphone, mot de passe. Compte actif tout de suite."""
    if accept_terms is not True:  # DEC-90 : case obligatoire
        raise AccountError("terms_required", "Acceptez les conditions d'utilisation.")
    email = normalize_email(email)
    phone = normalize_phone(phone)
    User = get_user_model()
    if User.objects.filter(email__iexact=email).exists():
        raise AccountError("email_taken", "Cette adresse e-mail est déjà utilisée.")
    candidate = User(username=phone, email=email, first_name=full_name[:150])
    validate_password(password, user=candidate)  # lève ValidationError, traitée par l'API
    now = timezone.now()
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                username=phone,
                email=email,
                password=password,
                first_name=full_name[:150],
                role=User.Role.SELLER,  # jamais admin
            )
            seller = SellerProfile.objects.create(
                user=user,
                full_name=full_name,
                # DEC-116 : plus de choix particulier / entreprise pour l'instant.
                legal_status=SellerProfile.LegalStatus.INDIVIDUAL,
                phone=phone,
                terms_accepted_at=now,
                # Actif tout de suite (activation automatique, sans admin).
                status=SellerProfile.Status.APPROVED,
                reviewed_at=now,
            )
    except IntegrityError as exc:
        if SellerProfile.objects.filter(phone=phone).exists():
            raise AccountError("phone_taken", "Ce numéro est déjà utilisé.") from exc
        raise AccountError("email_taken", "Cette adresse e-mail est déjà utilisée.") from exc
    send_email_confirmation(user)
    return seller


# --- Confirmation de l'e-mail (DEC-116)

_EMAIL_SALT = "visend.email-confirmation"
EMAIL_TOKEN_MAX_AGE = 7 * 24 * 3600  # 7 jours


def send_email_confirmation(user) -> None:
    """Envoie le lien de confirmation. DEC-175 : au plus un envoi toutes les
    `EMAIL_CONFIRMATION_RESEND_SECONDS` par compte, compté en base (`email_confirmation_sent_at`),
    pour éviter d'arroser une boîte e-mail de renvois. La toute première fois (inscription),
    cette date est vide : jamais de blocage inattendu à la création du compte."""
    profile = getattr(user, "seller_profile", None)
    now = timezone.now()
    if profile is not None:
        last = profile.email_confirmation_sent_at
        wait = timedelta(seconds=settings.EMAIL_CONFIRMATION_RESEND_SECONDS)
        if last is not None and now - last < wait:
            raise AccountError(
                "code_resend_too_soon",
                "Patientez avant de demander un nouveau lien.",
                {"retry_after_seconds": int((last + wait - now).total_seconds()) + 1},
            )
        profile.email_confirmation_sent_at = now
        profile.save(update_fields=["email_confirmation_sent_at", "updated_at"])
    token = signing.dumps({"u": str(user.public_id), "e": user.email}, salt=_EMAIL_SALT)
    link = f"{settings.FRONTEND_URL}/confirmer-email?jeton={token}"
    send_action_email(
        to=user.email,
        subject="Confirmez votre adresse e-mail Access Digital Groupe",
        greeting="Bonjour,",
        intro="Confirmez votre adresse e-mail en ouvrant ce lien :",
        action_label="Confirmer mon adresse",
        link=link,
        outro="Si vous n'avez pas créé de compte Access Digital Groupe, ignorez ce message.",
    )


def confirm_email(token: str) -> SellerProfile:
    try:
        data = signing.loads(token, salt=_EMAIL_SALT, max_age=EMAIL_TOKEN_MAX_AGE)
    except signing.BadSignature as exc:
        raise AccountError("invalid_token", "Lien invalide ou expiré.") from exc
    seller = (
        SellerProfile.objects.select_related("user")
        .filter(user__public_id=data.get("u"), user__email__iexact=data.get("e", ""))
        .first()
    )
    if seller is None:
        raise AccountError("invalid_token", "Lien invalide ou expiré.")
    if seller.email_verified_at is None:
        seller.email_verified_at = timezone.now()
        seller.save(update_fields=["email_verified_at", "updated_at"])
    return seller


# --- Mot de passe oublié (DEC-116, remplace la réinitialisation par SMS de DEC-87)


def send_password_reset(email: str) -> None:
    """Envoie un lien s'il existe un compte actif pour cette adresse ; sinon ne fait rien
    (la réponse de l'API est la même : on ne révèle pas si le compte existe)."""
    user = (
        get_user_model().objects.filter(email__iexact=(email or "").strip(), is_active=True).first()
    )
    if user is None:
        return
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    link = f"{settings.FRONTEND_URL}/mot-de-passe/nouveau?uid={uid}&jeton={token}"
    send_action_email(
        to=user.email,
        subject="Choisir un nouveau mot de passe Access Digital Groupe",
        greeting="Bonjour,",
        intro="Pour choisir un nouveau mot de passe, ouvrez ce lien :",
        action_label="Choisir un mot de passe",
        link=link,
        outro="Ce lien ne sert qu'une fois. Si vous n'avez rien demandé, ignorez ce message.",
    )


def reset_password(uid: str, token: str, password: str):
    User = get_user_model()
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(uid)))
    except (User.DoesNotExist, ValueError, TypeError, OverflowError) as exc:
        raise AccountError("invalid_token", "Lien invalide ou expiré.") from exc
    if not default_token_generator.check_token(user, token):
        raise AccountError("invalid_token", "Lien invalide ou expiré.")
    # B-13 (rapport admin, 22/12) : un employé désactivé entre-temps ne doit plus pouvoir
    # utiliser son lien d'invitation (ou de remise à zéro) — le jeton Django ne dépend pas
    # de `is_active`.
    if not user.is_active:
        raise AccountError("invalid_token", "Lien invalide ou expiré.")
    validate_password(password, user=user)  # lève ValidationError, traitée par l'API
    user.set_password(password)
    user.save(update_fields=["password"])
    return user


# --- Compte de versement, renseigné dans « Compte » avant le premier versement (DEC-116)


def set_payout_account(seller: SellerProfile, *, wallet: str, phone: str, account_name: str):
    """DEC-158 : premier compte seulement (jamais enregistré). Un compte déjà renseigné se
    change par `request_payout_change` (mot de passe puis code).

    Relecture : le profil est verrouillé (``select_for_update``) avant le contrôle « premier
    compte seulement », pour que deux ``PUT`` simultanés (double clic, deux appareils) ne
    puissent jamais tous les deux lire « aucun compte encore » et donc tous les deux réussir."""
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise AccountError("account_suspended", "Votre compte est suspendu.")
    if wallet not in SellerProfile.PayoutWallet.values:
        raise AccountError("invalid_wallet", "Choisissez Wave ou Orange Money.")
    if not account_name.strip():
        raise AccountError("account_name_required", "Indiquez le nom du titulaire du compte.")
    normalized_phone = normalize_phone(phone)
    account_name = account_name.strip()[:150]
    with transaction.atomic():
        locked = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        if locked.payout_wallet or locked.payout_phone:
            raise AccountError(
                "payout_change_requires_confirmation",
                "Un compte existe déjà : confirmez le changement par mot de passe et code.",
            )
        locked.payout_wallet = wallet
        locked.payout_phone = normalized_phone
        locked.payout_account_name = account_name
        locked.save(
            update_fields=["payout_wallet", "payout_phone", "payout_account_name", "updated_at"]
        )
    # Reflète aussi le changement sur l'objet `seller` passé par l'appelant : il peut être
    # une référence déjà en cache ailleurs (ex. `request.user.seller_profile`), lue juste
    # après par `me_payload` sans nouvelle requête (comportement inchangé pour l'appelant).
    seller.payout_wallet = wallet
    seller.payout_phone = normalized_phone
    seller.payout_account_name = account_name
    record(
        locked.user,
        "payout_account.set",
        locked,
        after={"wallet": wallet, "phone_masked": mask_phone(normalized_phone)},
    )
    return seller


# --- Changement d'un compte de versement existant (DEC-158) : mot de passe puis code e-mail ---

_PAYOUT_CODE_SALT = "visend.payout-code"


def _hash_payout_code(seller_id: int, request_id: int, code: str) -> str:
    return salted_hmac(_PAYOUT_CODE_SALT, f"{seller_id}:{request_id}:{code}").hexdigest()


def _send_payout_code_email(seller: SellerProfile, code: str) -> bool:
    minutes = max(1, settings.PAYOUT_CODE_TTL_SECONDS // 60)
    # E6 (rapport marque) : sans prénom, la salutation reste « Bonjour, » (pas « Bonjour
    # Bonjour, »).
    first_name = (seller.full_name or "").strip().split(" ")[0]
    return send_action_email(
        to=seller.user.email,
        subject="Code de confirmation : changement de compte de versement",
        greeting=f"Bonjour {first_name}," if first_name else "Bonjour,",
        intro=f"Voici votre code de confirmation pour changer votre compte de versement : "
        f"{code}. Il est valable {minutes} minutes.",
        action_label="Ouvrir mon compte",
        link=f"{settings.FRONTEND_URL}/app/compte",
        outro="Si vous n'êtes pas à l'origine de cette demande, ignorez ce message.",
    )


def _send_security_alert(seller: SellerProfile, *, intro: str) -> None:
    """E-mail d'alerte générique (verrouillage). Un échec est journalisé, jamais bloquant."""
    sent = send_action_email(
        to=seller.user.email,
        subject="Activité inhabituelle sur votre compte de versement",
        greeting="Bonjour,",
        intro=intro,
        action_label="Ouvrir mon compte",
        link=f"{settings.FRONTEND_URL}/app/compte",
        outro="Si ce n'est pas vous, contactez-nous dès que possible.",
    )
    if not sent:
        record(None, "payout_account.alert_failed", seller)


def _enforce_payout_change_not_locked(
    seller: SellerProfile, now, *, include_sent: bool = True
) -> None:
    """Devsecops #1 : plafond glissant sur 24 h (codes envoyés + échecs), compté en base. Au
    premier dépassement détecté, journalise l'événement et alerte le vendeur par e-mail — pas
    à nouveau pour le même épisode de verrouillage (aucun événement ``locked`` déjà journalisé
    pour cette même fin de blocage), pour ne pas gonfler le journal ni inonder sa boîte
    (devsecops, relecture 2/3 puis correction : la fenêtre figée de 1 minute laissait repartir
    une alerte si les appels bloqués étaient plus espacés, bien que ce soit le même
    verrouillage).

    ``include_sent=False`` : ``confirm`` n'applique pas le plafond de codes envoyés (bug
    relecture, voir ``payout_change_window_locked_until``)."""
    locked_until = payout_change_window_locked_until(seller, now, include_sent=include_sent)
    if locked_until is None:
        return
    from apps.audit.models import AuditEvent

    # Contre-relecture : vérification « déjà alerté ? » et écriture faites sous le verrou du
    # vendeur, pour que deux appels bloqués simultanés n'envoient pas deux alertes.
    with transaction.atomic():
        SellerProfile.objects.select_for_update().filter(pk=seller.pk).first()
        already_alerted_this_episode = AuditEvent.objects.filter(
            action="payout_account.locked",
            object_type=SellerProfile._meta.label_lower,
            object_id=str(seller.public_id),
            after__available_from=locked_until.isoformat(),
        ).exists()
        if not already_alerted_this_episode:
            record(
                None,
                "payout_account.locked",
                seller,
                after={"available_from": locked_until.isoformat()},
            )
    if not already_alerted_this_episode:
        until = timezone.localtime(locked_until).strftime("%d/%m/%Y à %H:%M")
        _send_security_alert(
            seller,
            intro="Trop de tentatives de changement de votre compte de versement ont été "
            f"détectées. Les nouvelles tentatives sont bloquées jusqu'au {until}.",
        )
    raise AccountError(
        "payout_change_locked",
        "Trop de tentatives de changement de compte. Réessayez plus tard.",
        {"available_from": locked_until.isoformat()},
    )


def request_payout_change(
    seller: SellerProfile, *, password: str, wallet: str, phone: str, account_name: str
) -> PayoutAccountChange | None:
    """Envoie un code par e-mail. ``None`` si aucun des 3 champs ne change (aucun code,
    aucune alerte, aucun blocage). Lève ``email_unavailable`` si l'envoi échoue : la demande
    reste ouverte, le vendeur peut redemander un code (seule exception à « l'e-mail ne
    bloque pas »).

    Mineur (relecture) : le vendeur est verrouillé (``select_for_update``) juste avant
    d'écrire la demande, pour qu'une double demande simultanée se déroule l'une après
    l'autre (jamais d'erreur 500 sur la contrainte d'unicité)."""
    now = timezone.now()
    # Vérifications et plafonds : hors transaction, pour que chaque échec (mot de passe,
    # verrouillage) soit immédiatement journalisé, même si la suite est abandonnée.
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise AccountError("account_suspended", "Votre compte est suspendu.")
    if not (seller.payout_wallet and seller.payout_phone):
        raise AccountError(
            "no_payout_account", "Aucun compte à changer : enregistrez-en un d'abord."
        )
    _enforce_payout_change_not_locked(seller, now)
    # Relecture devsecops #2 : comptage, vérification du mot de passe et enregistrement de
    # l'échec sont verrouillés ensemble (``select_for_update``) pour qu'aucune requête
    # simultanée ne puisse lire « pas encore verrouillé » avant qu'une autre n'enregistre son
    # échec — sinon le plafond de 5 essais peut être dépassé par des appels en parallèle.
    password_ok = False
    newly_locked = None
    with transaction.atomic():
        locked_seller = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        password_lock = payout_password_locked_until(locked_seller, now)
        if password_lock is not None:
            raise AccountError(
                "payout_password_locked",
                "Trop d'essais de mot de passe. Réessayez plus tard.",
                {"available_from": password_lock.isoformat()},
            )
        password_ok = locked_seller.user.check_password(password)
        if not password_ok:
            # Devsecops #2 : journalisé pour compter les échecs sur 1 h, toutes demandes
            # confondues (pas un compteur en cache, remis à zéro par un redémarrage).
            record(None, "payout_account.password_failed", seller)
            # Contre-relecture : calculé sous le même verrou, pour qu'un seul des appels
            # simultanés voie le passage au verrouillage et envoie l'alerte.
            newly_locked = payout_password_locked_until(locked_seller, now)
    if not password_ok:
        if newly_locked is not None:
            until = timezone.localtime(newly_locked).strftime("%d/%m/%Y à %H:%M")
            _send_security_alert(
                seller,
                intro="Plusieurs tentatives avec un mot de passe incorrect ont été faites "
                f"sur votre compte de versement. Les nouvelles tentatives sont bloquées "
                f"jusqu'au {until}.",
            )
        raise AccountError("invalid_password", "Mot de passe incorrect.")
    if wallet not in SellerProfile.PayoutWallet.values:
        raise AccountError("invalid_wallet", "Choisissez Wave ou Orange Money.")
    if not account_name.strip():
        raise AccountError("account_name_required", "Indiquez le nom du titulaire du compte.")
    new_phone = normalize_phone(phone)
    new_name = account_name.strip()[:150]
    if (wallet, new_phone, new_name) == (
        seller.payout_wallet,
        seller.payout_phone,
        seller.payout_account_name,
    ):
        return None
    # Devsecops #1 : même délai minimal qu'un renvoi, pour qu'on ne le contourne pas en
    # ouvrant simplement une nouvelle demande au lieu de redemander un code.
    last_sent = PayoutAccountChange.objects.filter(seller=seller).order_by("-code_sent_at").first()
    wait = timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS)
    if last_sent is not None and now - last_sent.code_sent_at < wait:
        retry_after = int((last_sent.code_sent_at + wait - now).total_seconds()) + 1
        raise AccountError(
            "code_resend_too_soon",
            "Patientez avant de redemander un code.",
            {"retry_after_seconds": retry_after},
        )

    code = f"{secrets.randbelow(1_000_000):06d}"
    with transaction.atomic():
        seller = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        PayoutAccountChange.objects.filter(
            seller=seller, consumed_at__isnull=True, invalidated_at__isnull=True
        ).update(invalidated_at=now)
        try:
            change = PayoutAccountChange.objects.create(
                seller=seller,
                new_wallet=wallet,
                new_phone=new_phone,
                new_account_name=new_name,
                code_sent_at=now,
                expires_at=now + timedelta(seconds=settings.PAYOUT_CODE_TTL_SECONDS),
            )
        except IntegrityError as exc:
            # Garde-fou (mineur) : le verrou ci-dessus rend ce cas improbable, gardé par sécurité.
            raise AccountError(
                "payout_change_in_progress", "Une demande est déjà en cours. Réessayez."
            ) from exc
        change.code_hash = _hash_payout_code(seller.pk, change.pk, code)
        change.save(update_fields=["code_hash"])
    if not _send_payout_code_email(seller, code):
        raise AccountError(
            "email_unavailable", "L'envoi du code a échoué. Réessayez dans un instant."
        )
    record(None, "payout_account.code_sent", seller)
    return change


def resend_payout_change_code(seller: SellerProfile) -> PayoutAccountChange:
    now = timezone.now()
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise AccountError("account_suspended", "Votre compte est suspendu.")
    _enforce_payout_change_not_locked(seller, now)
    with transaction.atomic():
        change = (
            PayoutAccountChange.objects.select_for_update()
            .filter(seller=seller, consumed_at__isnull=True, invalidated_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        if change is None:
            raise AccountError("no_pending_change", "Aucune demande de changement en cours.")
        wait = timedelta(seconds=settings.PAYOUT_CODE_RESEND_SECONDS)
        if now - change.code_sent_at < wait:
            retry_after = int((change.code_sent_at + wait - now).total_seconds()) + 1
            raise AccountError(
                "code_resend_too_soon",
                "Patientez avant de redemander un code.",
                {"retry_after_seconds": retry_after},
            )
        code = f"{secrets.randbelow(1_000_000):06d}"
        change.code_hash = _hash_payout_code(seller.pk, change.pk, code)
        change.code_sent_at = now
        change.expires_at = now + timedelta(seconds=settings.PAYOUT_CODE_TTL_SECONDS)
        # Devsecops #1 : un renvoi ne remet plus les essais à zéro (même code, même risque).
        change.save(update_fields=["code_hash", "code_sent_at", "expires_at"])
    if not _send_payout_code_email(seller, code):
        raise AccountError(
            "email_unavailable", "L'envoi du code a échoué. Réessayez dans un instant."
        )
    record(None, "payout_account.code_sent", seller)
    return change


def confirm_payout_change(seller: SellerProfile, *, code: str) -> SellerProfile:
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise AccountError("account_suspended", "Votre compte est suspendu.")
    # Bug relecture : seul le plafond d'échecs s'applique ici, jamais celui des codes
    # envoyés (sinon le code qui atteint ce plafond, ex. le 3e, ne serait jamais confirmable).
    _enforce_payout_change_not_locked(seller, timezone.now(), include_sent=False)
    error = None
    alert_phone = None
    hold_until = None
    with transaction.atomic():
        seller = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        # Revérifié dans la transaction : la suspension peut survenir entre l'envoi du code
        # et la confirmation (L3-B-13).
        if seller.status == SellerProfile.Status.SUSPENDED:
            raise AccountError("account_suspended", "Votre compte est suspendu.")
        change = (
            PayoutAccountChange.objects.select_for_update()
            .filter(seller=seller, consumed_at__isnull=True, invalidated_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        if change is None:
            raise AccountError("no_pending_change", "Aucune demande de changement en cours.")
        now = timezone.now()
        if change.expires_at < now:
            error = AccountError("code_expired", "Ce code a expiré. Demandez-en un nouveau.")
        else:
            change.attempts += 1
            expected = _hash_payout_code(seller.pk, change.pk, (code or "").strip())
            if constant_time_compare(change.code_hash, expected):
                change.consumed_at = now
            else:
                # Devsecops #1 : journalisé pour le plafond global de 10 échecs sur 24 h,
                # toutes demandes confondues (pas seulement les 5 essais de celle-ci).
                record(None, "payout_account.code_failed", seller)
                if change.attempts >= settings.PAYOUT_CODE_MAX_ATTEMPTS:
                    change.invalidated_at = now
                    error = AccountError("too_many_attempts", "Trop d'essais. Recommencez.")
                else:
                    error = AccountError(
                        "invalid_code",
                        "Code incorrect.",
                        {"attempts_left": settings.PAYOUT_CODE_MAX_ATTEMPTS - change.attempts},
                    )
            change.save(update_fields=["attempts", "consumed_at", "invalidated_at"])
        if error is None:
            before = {
                "wallet": seller.payout_wallet,
                "phone_masked": mask_phone(seller.payout_phone),
            }
            seller.payout_wallet = change.new_wallet
            seller.payout_phone = change.new_phone
            seller.payout_account_name = change.new_account_name
            seller.payout_changed_at = now
            seller.save(
                update_fields=[
                    "payout_wallet",
                    "payout_phone",
                    "payout_account_name",
                    "payout_changed_at",
                    "updated_at",
                ]
            )
            hold_until = now + PAYOUT_ACCOUNT_HOLD
            alert_phone = change.new_phone
            record(
                seller.user,
                "payout_account.changed",
                seller,
                before=before,
                after={
                    "wallet": change.new_wallet,
                    "phone_masked": mask_phone(change.new_phone),
                    "hold_until": hold_until.isoformat(),
                },
            )
    if error is not None:
        raise error
    _send_payout_change_alert(seller, phone=alert_phone, hold_until=hold_until)
    return seller


def _send_payout_change_alert(seller: SellerProfile, *, phone: str, hold_until) -> None:
    """E-mail d'alerte après confirmation. Un échec ne défait jamais le changement (H-2) :
    seulement journalisé, visible dans le journal du vendeur."""
    when = timezone.localtime(timezone.now()).strftime("%d/%m/%Y à %H:%M")
    until = timezone.localtime(hold_until).strftime("%d/%m/%Y à %H:%M")
    whatsapp = settings.SUPPORT_WHATSAPP_NUMBER
    sent = send_action_email(
        to=seller.user.email,
        subject="Votre compte de versement a été modifié",
        greeting="Bonjour,",
        intro=f"Votre compte de versement a été modifié le {when} : numéro {mask_phone(phone)}.",
        paragraphs=(
            f"Les versements vers ce compte reprendront le {until} (72 h après la confirmation).",
            "Ce n'est pas vous ? Contactez-nous.",
        ),
        action_label="Contacter le support",
        link=f"https://wa.me/{whatsapp}" if whatsapp else f"{settings.FRONTEND_URL}/app/compte",
        outro="Access Digital Groupe",
    )
    if not sent:
        record(None, "payout_account.alert_failed", seller)


def send_phone_code(seller: SellerProfile) -> None:
    """Envoie un nouveau code, sauf si le précédent date de moins de PHONE_CODE_RESEND_SECONDS."""
    if seller.phone_verified_at:
        raise AccountError("phone_already_verified", "Ce numéro est déjà confirmé.")
    now = timezone.now()
    last = seller.phone_verifications.order_by("-created_at").first()
    wait = timedelta(seconds=settings.PHONE_CODE_RESEND_SECONDS)
    if last is not None and now - last.created_at < wait:
        raise AccountError(
            "code_resend_too_soon",
            "Patientez avant de demander un nouveau code.",
            {"retry_after_seconds": int((last.created_at + wait - now).total_seconds()) + 1},
        )
    code = f"{secrets.randbelow(1_000_000):06d}"
    PhoneVerification.objects.create(
        seller=seller,
        code_hash=_hash_code(seller.pk, code),
        expires_at=now + timedelta(seconds=settings.PHONE_CODE_TTL_SECONDS),
    )
    get_sms_sender().send(
        seller.phone, f"Access Digital Groupe : votre code de confirmation est {code}."
    )


def verify_phone(seller: SellerProfile, code: str) -> SellerProfile:
    if seller.phone_verified_at:
        return seller
    # L'erreur est levée APRÈS la transaction : sinon l'essai raté serait annulé avec elle,
    # et le nombre d'essais ne serait jamais limité.
    error = None
    with transaction.atomic():
        attempt = (
            seller.phone_verifications.select_for_update()
            .filter(consumed_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        now = timezone.now()
        if attempt is None or attempt.expires_at < now:
            error = AccountError("code_expired", "Ce code a expiré. Demandez-en un nouveau.")
        elif attempt.attempts >= settings.PHONE_CODE_MAX_ATTEMPTS:
            error = AccountError("too_many_attempts", "Trop d'essais. Demandez un nouveau code.")
        else:
            attempt.attempts += 1
            expected = _hash_code(seller.pk, (code or "").strip())
            if constant_time_compare(attempt.code_hash, expected):
                attempt.consumed_at = now
                attempt.save(update_fields=["attempts", "consumed_at"])
                seller.phone_verified_at = now
                seller.save(update_fields=["phone_verified_at", "updated_at"])
            else:
                attempt.save(update_fields=["attempts"])
                error = AccountError(
                    "invalid_code",
                    "Code incorrect.",
                    {"attempts_left": settings.PHONE_CODE_MAX_ATTEMPTS - attempt.attempts},
                )
    if error is not None:
        raise error
    return seller


def submit_verification_documents(
    seller: SellerProfile,
    *,
    id_document,
    payout_wallet: str,
    payout_phone: str,
    payout_account_name: str,
) -> SellerProfile:
    """Dépôt de la CNI et du compte de versement (DEC-75). Le compte reste à valider par l'admin."""
    if seller.status in (SellerProfile.Status.APPROVED, SellerProfile.Status.SUSPENDED):
        raise AccountError(
            "documents_locked",
            "Votre compte a déjà été examiné : contactez Access Digital Groupe"
            " pour modifier ces informations.",
        )
    if not seller.phone_verified_at:
        raise AccountError("phone_not_verified", "Confirmez d'abord votre numéro de téléphone.")
    if payout_wallet not in SellerProfile.PayoutWallet.values:
        raise AccountError("invalid_wallet", "Choisissez Wave ou Orange Money.")
    name = id_document.name or ""
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if extension not in ID_DOCUMENT_EXTENSIONS:
        raise AccountError("invalid_document", "Photo de la CNI : formats JPG, PNG ou WebP.")
    if id_document.size > ID_DOCUMENT_MAX_BYTES:
        raise AccountError("invalid_document", "Photo de la CNI trop lourde (10 Mo maximum).")
    if not looks_like_image(id_document):
        # security-architecture §6 : on vérifie le contenu réel, pas seulement l'extension.
        raise AccountError("invalid_document", "Le fichier n'est pas une image valide.")
    payout_phone = normalize_phone(payout_phone)
    with transaction.atomic():
        if seller.id_document:
            seller.id_document.delete(save=False)  # on ne garde pas d'ancienne pièce d'identité
        seller.id_document = id_document
        seller.payout_wallet = payout_wallet
        seller.payout_phone = payout_phone
        seller.payout_account_name = payout_account_name
        seller.status = SellerProfile.Status.PENDING_REVIEW
        seller.save()
    return seller


# --- Revue des comptes par l'admin (DEC-75, DEC-80) -------------------------------------------

S = SellerProfile.Status


def _review(
    seller: SellerProfile,
    admin,
    *,
    allowed_from: set,
    to_status: str,
    note: str,
    action: str,
    after_save=None,
) -> SellerProfile:
    """``after_save`` : appelé avec le profil verrouillé, dans la même transaction, après
    l'écriture au journal (ex. clôture d'une contestation en attente à la réactivation, A-9)."""
    from apps.audit.services import record

    with transaction.atomic():
        locked = SellerProfile.objects.select_for_update().get(pk=seller.pk)
        if locked.status not in allowed_from:
            raise AccountError(
                "invalid_review",
                "Action impossible dans l'état actuel du compte.",
                {"status": locked.status},
            )
        before = {"status": locked.status}
        locked.status = to_status
        locked.review_note = note
        locked.reviewed_by = admin
        locked.reviewed_at = timezone.now()
        locked.save()
        record(admin, action, locked, before=before, after={"status": to_status, "note": note})
        if after_save is not None:
            after_save(locked)
    seller.refresh_from_db()
    return seller


def approve_seller(seller: SellerProfile, admin) -> SellerProfile:
    """DEC-75 : téléphone confirmé, CNI et compte de versement déposés avant validation."""
    if not seller.phone_verified_at:
        raise AccountError("phone_not_verified", "Le téléphone du vendeur n'est pas confirmé.")
    if not (
        seller.id_document
        and seller.payout_wallet
        and seller.payout_phone
        and seller.payout_account_name
    ):
        raise AccountError("documents_missing", "La CNI ou le compte de versement manque.")
    return _review(
        seller,
        admin,
        allowed_from={S.PENDING_REVIEW, S.REJECTED},
        to_status=S.APPROVED,
        note="",
        action="seller.approved",
    )


def reject_seller(seller: SellerProfile, admin, reason: str) -> SellerProfile:
    if not reason.strip():
        raise AccountError("reason_required", "Indiquez le motif du refus.")
    return _review(
        seller,
        admin,
        allowed_from={S.PENDING_REVIEW},
        to_status=S.REJECTED,
        note=reason.strip(),
        action="seller.rejected",
    )


def suspend_seller(seller: SellerProfile, admin, reason: str) -> SellerProfile:
    """DEC-80 : plus de catalogue ni de commande ; historique conservé."""
    if not reason.strip():
        raise AccountError("reason_required", "Indiquez le motif de la suspension.")
    return _review(
        seller,
        admin,
        allowed_from={S.APPROVED},
        to_status=S.SUSPENDED,
        note=reason.strip(),
        action="seller.suspended",
    )


def reactivate_seller(seller: SellerProfile, admin) -> SellerProfile:
    def _close_pending_appeal(locked_seller):
        # Import local : évite un cycle (apps.accounts.appeals importe `reactivate_seller`).
        from apps.accounts.appeals import close_pending_appeal_on_reactivation

        close_pending_appeal_on_reactivation(locked_seller, admin)

    return _review(
        seller,
        admin,
        allowed_from={S.SUSPENDED},
        to_status=S.APPROVED,
        note="",
        action="seller.reactivated",
        after_save=_close_pending_appeal,
    )


# --- Employés (DEC-156) : comptes créés par l'admin, sans inscription publique


def send_staff_invitation(user) -> bool:
    """Lien pour que l'employé choisisse lui-même son mot de passe : l'admin ne le connaît
    jamais. Renvoie False si l'e-mail n'est pas parti (l'admin peut renvoyer le lien)."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    link = f"{settings.FRONTEND_URL}/mot-de-passe/nouveau?uid={uid}&jeton={token}"
    return send_action_email(
        to=user.email,
        subject="Votre accès employé Access Digital Groupe",
        greeting=f"Bonjour {user.first_name},".replace(" ,", ","),
        intro=(
            "L'équipe Access Digital Groupe vous a créé un accès employé. "
            "Choisissez votre mot de passe en ouvrant ce lien :"
        ),
        action_label="Choisir mon mot de passe",
        link=link,
        outro="Vous vous connecterez ensuite avec cette adresse e-mail sur la page Connexion.",
    )


def create_staff(*, admin, full_name: str, email: str):
    """Crée un compte employé actif, sans mot de passe utilisable tant qu'il n'en a pas choisi."""
    User = get_user_model()
    email = email.strip().lower()
    if User.objects.filter(email__iexact=email).exists():
        raise AccountError("email_taken", "Un compte existe déjà avec cette adresse e-mail.")
    user = User(
        username=f"employe-{email}"[:150],
        email=email,
        first_name=" ".join(full_name.split())[:150],
        role=User.Role.STAFF,
        is_active=True,
    )
    user.set_unusable_password()
    user.save()
    record(admin, "staff.created", user, after={"full_name": user.first_name, "email": email})
    return user


def set_staff_active(*, admin, user, active: bool):
    if user.is_active == active:
        return user
    user.is_active = active
    user.save(update_fields=["is_active"])
    record(
        admin,
        "staff.reactivated" if active else "staff.deactivated",
        user,
        before={"active": not active},
        after={"active": active},
    )
    return user
