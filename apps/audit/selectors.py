"""Lecture du journal (DEC-97) : qui a fait quoi, quand, avec quels montants."""

from apps.audit.models import AuditEvent

# Libellés montrés à l'admin. Une action inconnue garde son code (jamais masquée).
ACTION_LABELS = {
    "dispute.opened": "Litige ouvert par le vendeur",
    "dispute.closed": "Litige clos",
    "order.transition": "Étape changée",
    "order.cancelled_by_admin": "Commande annulée par Access Digital Groupe",
    "order.delivery_recorded": "Livraison saisie",
    "order.cash_remitted": "Espèces reçues",
    "order.mobile_payment_confirmed": "Paiement confirmé",
    "order.refused_returned": "Produits refusés revenus au dépôt",
    "order.customer_returned": "Produits rendus après paiement (retour client)",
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
    "settings.catalog.updated": "Seuil de stock bas modifié",
    "order.items_missing": "Produit manquant signalé",
    "order.seller_choice": "Choix du vendeur après un manquant",
    "product.units_missing": "Exemplaires introuvables (commande)",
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
            "actor": _actor_name(e.actor) if e.actor else "Plateforme",
            "at": e.created_at,
            "before": e.before or {},
            "after": e.after or {},
        }
        for e in events
    ]


# Catégories du journal global (filtre de l'écran SC-41).
CATEGORIES = {
    "money": [
        "order.cash_remitted",
        "order.mobile_payment_confirmed",
        "payout.",
        "subscription.",
        "settings.receiving_accounts.",
    ],
    "stock": [
        "product.stock_adjusted",
        "product.units_missing",
        "order.items_missing",
        "order.refused_returned",
        "order.delivery_recorded",
    ],
    "sellers": ["seller."],
    "orders": ["order."],
    "products": ["product."],
    "cities": ["city."],
}


def _object_labels(events) -> dict[tuple[str, str], tuple[str, str]]:
    """Nom lisible et lien de chaque objet, chargés par type en une requête chacun."""
    from apps.accounts.models import SellerProfile
    from apps.catalog.models import Product
    from apps.commissions.models import Payout
    from apps.logistics.models import DeliveryCity
    from apps.orders.models import Order

    wanted: dict[str, set[str]] = {}
    for e in events:
        wanted.setdefault(e.object_type, set()).add(e.object_id)
    labels: dict[tuple[str, str], tuple[str, str]] = {}
    for o in Order.objects.filter(public_id__in=wanted.get("orders.order", ())):
        labels["orders.order", str(o.public_id)] = (
            f"Commande de {o.customer_name}",
            f"/admin/commandes/{o.public_id}",
        )
    for s in SellerProfile.objects.filter(public_id__in=wanted.get("accounts.sellerprofile", ())):
        labels["accounts.sellerprofile", str(s.public_id)] = (
            f"Vendeur {s.full_name}",
            f"/admin/vendeurs/{s.public_id}",
        )
    for p in Product.objects.filter(public_id__in=wanted.get("catalog.product", ())):
        labels["catalog.product", str(p.public_id)] = (
            f"Produit {p.name}",
            f"/admin/produits/{p.public_id}",
        )
    city_ids = [i for i in wanted.get("logistics.deliverycity", ()) if i.isdigit()]
    for c in DeliveryCity.objects.filter(pk__in=city_ids):
        labels["logistics.deliverycity", str(c.pk)] = (f"Ville {c.name}", "/admin/villes")
    payout_ids = [i for i in wanted.get("commissions.payout", ()) if i.isdigit()]
    for p in Payout.objects.select_related("seller").filter(pk__in=payout_ids):
        labels["commissions.payout", str(p.pk)] = (
            f"Versement à {p.seller.full_name}",
            "/admin/commissions",
        )
    return labels


def global_journal(*, category: str = "", actor: str = "") -> list:
    """Journal de toutes les actions, du plus récent au plus ancien (SC-41)."""
    from django.db.models import Q

    events = AuditEvent.objects.select_related("actor__seller_profile").order_by(
        "-created_at", "-id"
    )
    prefixes = CATEGORIES.get(category)
    if prefixes:
        match = Q()
        for prefix in prefixes:
            match |= Q(action__startswith=prefix)
        events = events.filter(match)
    if actor:
        events = events.filter(actor__username__icontains=actor)
    return events


def describe(events) -> list[dict]:
    labels = _object_labels(events)
    return [
        {
            "action": e.action,
            "label": ACTION_LABELS.get(e.action, e.action),
            "actor": _actor_name(e.actor) if e.actor else "Plateforme",
            "at": e.created_at,
            "before": e.before or {},
            "after": e.after or {},
            "object": labels.get((e.object_type, e.object_id), ("", ""))[0],
            "link": labels.get((e.object_type, e.object_id), ("", ""))[1],
        }
        for e in events
    ]
