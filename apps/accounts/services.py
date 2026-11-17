"""Inscription et vérification des vendeurs (DEC-74, DEC-75).

Règles appliquées :
- Une inscription publique crée TOUJOURS un e-commerçant, jamais un admin (CLAUDE.md).
- Le téléphone, normalisé, sert d'identifiant de connexion ; il est confirmé par code SMS.
- Le compte reste « en attente de validation » : l'admin le valide avant la première commande.
- Le code SMS n'est jamais stocké en clair ; essais et renvois sont limités.
"""

import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.accounts.models import PhoneVerification, SellerProfile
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


def _looks_like_image(uploaded) -> bool:
    """Signature binaire JPEG, PNG ou WebP."""
    head = uploaded.read(12)
    uploaded.seek(0)
    return (
        head.startswith(b"\xff\xd8\xff")
        or head.startswith(b"\x89PNG\r\n\x1a\n")
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    )


def _hash_code(seller_id: int, code: str) -> str:
    return salted_hmac("visend.phone-code", f"{seller_id}:{code}").hexdigest()


def register_seller(
    *, full_name: str, phone: str, legal_status: str, password: str, accept_terms: bool
) -> SellerProfile:
    if accept_terms is not True:  # DEC-90 : case obligatoire
        raise AccountError("terms_required", "Acceptez les conditions d'utilisation.")
    phone = normalize_phone(phone)
    if legal_status not in SellerProfile.LegalStatus.values:
        raise AccountError("invalid_legal_status", "Statut juridique invalide.")
    User = get_user_model()
    candidate = User(username=phone, first_name=full_name[:150])
    validate_password(password, user=candidate)  # lève ValidationError, traitée par l'API
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                username=phone,
                password=password,
                first_name=full_name[:150],
                role=User.Role.SELLER,  # jamais admin
            )
            seller = SellerProfile.objects.create(
                user=user,
                full_name=full_name,
                legal_status=legal_status,
                phone=phone,
                terms_accepted_at=timezone.now(),
            )
    except IntegrityError as exc:
        raise AccountError("phone_taken", "Ce numéro est déjà utilisé.") from exc
    send_phone_code(seller)
    return seller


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
    get_sms_sender().send(seller.phone, f"VISEND : votre code de confirmation est {code}.")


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
            "Votre compte a déjà été examiné : contactez VISEND pour modifier ces informations.",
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
    if not _looks_like_image(id_document):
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
    seller: SellerProfile, admin, *, allowed_from: set, to_status: str, note: str, action: str
) -> SellerProfile:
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
    return _review(
        seller,
        admin,
        allowed_from={S.SUSPENDED},
        to_status=S.APPROVED,
        note="",
        action="seller.reactivated",
    )
