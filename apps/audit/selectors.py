"""Lecture du journal (DEC-97) : qui a fait quoi, quand, avec quels montants."""

from apps.audit.models import AuditEvent

# Libellés montrés à l'admin. Une action inconnue garde son code (jamais masquée).
ACTION_LABELS = {
    "order.transition": "Étape changée",
    "order.cancelled_by_admin": "Commande annulée par VISEND",
    "order.delivery_recorded": "Livraison saisie",
    "order.cash_remitted": "Espèces reçues",
    "order.mobile_payment_confirmed": "Paiement confirmé",
    "order.refused_returned": "Produits refusés revenus au dépôt",
    "seller.approved": "Vendeur validé",
    "seller.rejected": "Demande refusée",
    "seller.suspended": "Vendeur suspendu",
    "seller.reactivated": "Vendeur réactivé",
    "seller.id_document.viewed": "CNI consultée",
    "payout.approved": "Versement validé",
    "payout.succeeded": "Versement réussi",
    "payout.failed": "Versement échoué",
    "settings.receiving_accounts.updated": "Numéros de réception modifiés",
    "subscription.activated": "Abonnement activé ou prolongé",
    "city.created": "Ville ajoutée",
    "city.updated": "Ville modifiée",
    "product.created": "Produit créé",
    "product.updated": "Produit modifié",
    "product.stock_adjusted": "Stock corrigé",
    "product.media_added": "Média ajouté",
    "product.media_removed": "Média retiré",
}


def _actor_name(user) -> str:
    profile = getattr(user, "seller_profile", None)
    return profile.full_name if profile is not None else user.username


def journal_for(obj) -> list[dict]:
    """Toutes les lignes du journal d'un objet, de la plus ancienne à la plus récente."""
    object_id = str(getattr(obj, "public_id", None) or obj.pk)
    events = (
        AuditEvent.objects.filter(object_type=obj._meta.label_lower, object_id=object_id)
        .select_related("actor__seller_profile")
        .order_by("created_at", "id")
    )
    return [
        {
            "action": e.action,
            "label": ACTION_LABELS.get(e.action, e.action),
            "actor": _actor_name(e.actor),
            "at": e.created_at,
            "before": e.before or {},
            "after": e.after or {},
        }
        for e in events
    ]
