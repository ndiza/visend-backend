"""Bienvenue au premier abonnement activé (DEC-157).

- E-mail envoyé **une seule fois** par vendeur, au premier abonnement payé et activé (paiement en
  ligne ou activation par l'admin). Les renouvellements suivants n'en envoient pas.
- Le même message s'affiche à l'écran à la première ouverture de l'espace vendeur, jusqu'à ce que
  le vendeur le ferme (`welcome_seen_at`).
"""

import logging

from django.conf import settings
from django.db import transaction
from django.utils import formats, timezone

from apps.accounts.models import SellerProfile
from apps.integrations.email import send_action_email
from apps.subscriptions.models import Subscription

logger = logging.getLogger("visend.welcome")

# I-mineur (relecture) : compte aussi `replaced` (DEC-165 (1)). Une période remplacée par un
# changement de niveau a bien été activée une fois : l'exclure ferait artificiellement
# retomber le compte à 1 pour un vendeur dont la toute première période a été remplacée
# pendant la grâce, ce qui redéclencherait à tort « premier abonnement ».
_PAID = (Subscription.Status.ACTIVE, Subscription.Status.EXPIRED, Subscription.Status.REPLACED)


def is_first_subscription(seller: SellerProfile) -> bool:
    """Le vendeur n'a encore eu qu'un seul abonnement payé (celui qui vient d'être activé)."""
    return seller.subscriptions.filter(status__in=_PAID).count() == 1


def show_welcome(seller: SellerProfile) -> bool:
    """Message de bienvenue à l'écran : premier abonnement, pas encore fermé par le vendeur."""
    return seller.welcome_seen_at is None and is_first_subscription(seller)


def mark_welcome_seen(seller: SellerProfile) -> None:
    if seller.welcome_seen_at is None:
        seller.welcome_seen_at = timezone.now()
        seller.save(update_fields=["welcome_seen_at", "updated_at"])


def schedule_welcome_email(subscription: Subscription) -> None:
    """À appeler dans la transaction qui active l'abonnement : l'e-mail part après validation."""
    seller_id = subscription.seller_id
    transaction.on_commit(lambda: send_welcome_email(seller_id))


def send_welcome_email(seller_id: int) -> bool:
    with transaction.atomic():
        seller = SellerProfile.objects.select_for_update().select_related("user").get(pk=seller_id)
        if seller.welcome_email_sent_at is not None or not is_first_subscription(seller):
            return False
        subscription = (
            seller.subscriptions.filter(status=Subscription.Status.ACTIVE)
            .order_by("-ends_at", "-starts_at")
            .first()
        )
        if subscription is None or not seller.user.email:
            return False
        # Noté avant l'envoi : jamais deux e-mails de bienvenue, même si l'envoi est relancé.
        seller.welcome_email_sent_at = timezone.now()
        seller.save(update_fields=["welcome_email_sent_at", "updated_at"])
    first_name = (seller.full_name or "").split(" ")[0] or "et bienvenue"
    end = formats.date_format(timezone.localtime(subscription.ends_at), "j F Y")
    sent = send_action_email(
        to=seller.user.email,
        subject=f"Félicitations, votre abonnement Niveau {subscription.plan_id} est activé !",
        greeting=f"Félicitations {first_name}, votre abonnement Niveau {subscription.plan_id} "
        "est activé ! 🎉",
        intro="Bienvenue chez Access Digital Groupe. Votre espace de vente est prêt : vous pouvez "
        "dès maintenant choisir vos produits dans le catalogue, les partager sur WhatsApp et "
        "passer vos commandes.",
        paragraphs=(
            "Vous vendez sans limite de commandes et sans frais par commande (hors abonnement "
            "mensuel). Si un client refuse un colis, le retour est pris en charge par Access "
            "Digital Groupe, sans frais pour vous. Nous stockons, livrons et encaissons pour "
            "vous, et votre commission vous est versée 24 h ouvrées après l'encaissement.",
            "Vos formations sont aussi disponibles dès maintenant, dans « Mes formations ».",
        ),
        steps_title="Pour bien démarrer :",
        steps=(
            "Suivez vos formations",
            "Choisissez vos premiers produits",
            "Partagez-les à vos clients",
            "Passez votre première commande",
        ),
        action_label="Ouvrir mon espace",
        link=f"{settings.FRONTEND_URL}/app",
        outro=f"Votre abonnement est actif jusqu'au {end}. Une question ? Écrivez-nous sur "
        "WhatsApp depuis votre espace.",
    )
    if not sent:
        logger.warning("E-mail de bienvenue non envoyé (vendeur %s).", seller_id)
    return sent
