import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from apps.core.models import PublicIdModel, TimeStampedModel
from apps.core.storage import PrivateMediaStorage


class User(AbstractUser):
    """Utilisateur VISEND.

    Aucun droit admin par défaut : une inscription publique crée toujours un e-commerçant
    (CLAUDE.md, règles critiques). Le rôle admin ne s'attribue que manuellement.
    """

    class Role(models.TextChoices):
        SELLER = "seller", "E-commerçant"
        ADMIN = "admin", "Administrateur"
        # DEC-156 : employé ajouté par l'admin. Tâches du quotidien, aucun chiffre financier.
        STAFF = "staff", "Employé"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.SELLER)

    class Meta:
        db_table = "accounts_user"
        constraints = [
            models.CheckConstraint(
                condition=Q(role__in=["seller", "admin", "staff"]), name="user_role_valid"
            ),
            # DEC-116 : l'e-mail sert à se connecter, il est donc unique (sans tenir compte
            # des majuscules). Les anciens comptes sans e-mail restent permis.
            models.UniqueConstraint(
                Lower("email"), condition=~Q(email=""), name="user_email_unique_ci"
            ),
        ]


def _private_storage():
    """Stockage des pièces d'identité : hors de MEDIA_ROOT, jamais servi par une URL publique."""
    return PrivateMediaStorage()


def _id_document_path(instance, filename):
    """Nom de fichier aléatoire : on ne garde ni le nom d'origine ni l'identité du vendeur."""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"id-documents/{uuid.uuid4().hex}.{extension}"


class SellerProfile(PublicIdModel, TimeStampedModel):
    """Profil d'un e-commerçant (DEC-74, DEC-75)."""

    class LegalStatus(models.TextChoices):
        INDIVIDUAL = "individual", "Particulier"
        COMPANY = "company", "Entreprise"

    class PayoutWallet(models.TextChoices):
        WAVE = "wave", "Wave"
        ORANGE_MONEY = "orange_money", "Orange Money"

    class Status(models.TextChoices):
        PENDING_REVIEW = "pending_review", "En attente de validation"
        APPROVED = "approved", "Validé"
        REJECTED = "rejected", "Refusé"
        SUSPENDED = "suspended", "Suspendu"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="seller_profile"
    )
    full_name = models.CharField(max_length=150)
    legal_status = models.CharField(max_length=16, choices=LegalStatus.choices)
    phone = models.CharField(max_length=20, unique=True)
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    # DEC-116 : confirmation de l'e-mail par un lien. Ne bloque rien (compte actif tout de suite).
    email_verified_at = models.DateTimeField(null=True, blank=True)
    # DEC-175 : date du dernier envoi (inscription ou renvoi), pour un délai minimal entre deux
    # renvois (EMAIL_CONFIRMATION_RESEND_SECONDS).
    email_confirmation_sent_at = models.DateTimeField(null=True, blank=True)
    # DEC-90 : preuve de l'acceptation des conditions d'utilisation à l'inscription.
    # Vide pour les comptes créés avant cette règle.
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    # DEC-157 : bienvenue au premier abonnement activé, une seule fois (e-mail, puis écran).
    welcome_email_sent_at = models.DateTimeField(null=True, blank=True)
    welcome_seen_at = models.DateTimeField(null=True, blank=True)
    # DEC-75 : accessible uniquement à l'admin, chaque consultation est journalisée (audit).
    id_document = models.FileField(
        storage=_private_storage, upload_to=_id_document_path, blank=True
    )
    # DEC-75 : le compte de versement doit être au nom du vendeur ; l'admin le vérifie.
    payout_wallet = models.CharField(max_length=16, choices=PayoutWallet.choices, blank=True)
    payout_phone = models.CharField(max_length=20, blank=True)
    payout_account_name = models.CharField(max_length=150, blank=True)
    # DEC-158 : instant de la dernière confirmation d'un changement de compte de versement.
    # Vide : premier compte, ou compte déjà enregistré avant ce lot (H-1, H-4) — jamais bloqué.
    payout_changed_at = models.DateTimeField(null=True, blank=True)
    # DEC-74 : exigé au-delà d'un seuil encore à décider (PD-44).
    ninea = models.CharField(max_length=32, blank=True)
    # PD-22 : données de marque pour les étiquettes, encore à décider.
    brand_name = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING_REVIEW)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # Motif d'un refus ou d'une suspension, montré au vendeur (SC-04, SC-31).
    review_note = models.CharField(max_length=500, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_seller_profiles",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending_review", "approved", "rejected", "suspended"]),
                name="seller_profile_status_valid",
            ),
            # Un compte validé l'a été à une date connue. DEC-116 : sans admin (reviewed_by
            # vide) quand il est activé automatiquement à l'inscription.
            models.CheckConstraint(
                condition=~Q(status="approved") | Q(reviewed_at__isnull=False),
                name="seller_profile_approved_has_date",
            ),
        ]

    def __str__(self):
        return self.full_name


class PhoneVerification(models.Model):
    """Code SMS de confirmation du téléphone (DEC-75).

    Le code n'est jamais stocké en clair : seule son empreinte (HMAC) est conservée.
    Durée de validité, nombre d'essais et délai de renvoi : réglages PHONE_CODE_* (PD-45).
    """

    seller = models.ForeignKey(
        SellerProfile, on_delete=models.CASCADE, related_name="phone_verifications"
    )
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["seller", "-created_at"], name="phone_verif_recent_idx")]

    def __str__(self):
        return f"Vérification {self.seller_id} ({self.created_at:%Y-%m-%d %H:%M})"


class PayoutAccountChange(models.Model):
    """Demande de changement de compte de versement, confirmée par un code à usage unique
    envoyé par e-mail (DEC-158). Le code n'est jamais stocké en clair : seule son empreinte
    (HMAC, propre à cette demande) est conservée."""

    seller = models.ForeignKey(
        SellerProfile, on_delete=models.CASCADE, related_name="payout_changes"
    )
    new_wallet = models.CharField(max_length=16, choices=SellerProfile.PayoutWallet.choices)
    new_phone = models.CharField(max_length=20)
    new_account_name = models.CharField(max_length=150)
    code_hash = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    code_sent_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)  # confirmé
    invalidated_at = models.DateTimeField(null=True, blank=True)  # trop d'essais, ou remplacée

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["seller"],
                condition=Q(consumed_at__isnull=True, invalidated_at__isnull=True),
                name="payout_change_one_open_per_seller",
            ),
        ]
        indexes = [models.Index(fields=["seller", "-created_at"], name="payout_change_recent_idx")]

    def __str__(self):
        return f"Changement de versement {self.seller_id} ({self.created_at:%Y-%m-%d %H:%M})"


class SuspensionAppeal(PublicIdModel, TimeStampedModel):
    """Contestation d'une suspension par le vendeur (DEC-163) : l'admin répond sous 5 jours
    (DEC-174 ; « levée » réactive le vendeur, « maintenue » ne change rien)."""

    class Status(models.TextChoices):
        PENDING = "pending", "En attente"
        LIFTED = "lifted", "Levée"
        UPHELD = "upheld", "Maintenue"

    seller = models.ForeignKey(
        SellerProfile, on_delete=models.PROTECT, related_name="suspension_appeals"
    )
    # Copie de `reviewed_at` au dépôt : rattache la demande à cette suspension précise, même
    # si le vendeur est réactivé puis suspendu de nouveau plus tard.
    suspended_at = models.DateTimeField()
    text = models.TextField(max_length=1000)
    respond_by = models.DateTimeField()
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    response = models.TextField(max_length=1000, blank=True)
    responded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending", "lifted", "upheld"]),
                name="appeal_status_valid",
            ),
            # Une seule contestation ouverte à la fois par vendeur (H-21 : une nouvelle est
            # possible après une réponse « maintenue », pas pendant qu'une est « en attente »).
            models.UniqueConstraint(
                fields=["seller"],
                condition=Q(status="pending"),
                name="appeal_one_pending_per_seller",
            ),
            models.CheckConstraint(
                condition=Q(status="pending") | (Q(responded_at__isnull=False) & ~Q(response="")),
                name="appeal_answered_has_response",
            ),
        ]
        indexes = [models.Index(fields=["seller", "-created_at"], name="appeal_recent_idx")]

    def __str__(self):
        return f"Contestation {self.seller_id} ({self.created_at:%Y-%m-%d %H:%M})"
