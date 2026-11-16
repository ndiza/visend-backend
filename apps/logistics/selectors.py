"""Lectures logistiques portant une règle."""

from apps.accounts.models import SellerProfile
from apps.logistics.models import DeliveryAttempt
from apps.orders.models import Order


def refusal_stats_for(seller: SellerProfile) -> dict:
    """DEC-85 : taux de refus d'un vendeur, pour que l'admin puisse l'avertir ou le suspendre.

    Parmi les commandes du vendeur qui ont eu au moins une tentative de livraison, part de
    celles où le client a refusé le colis entier.
    """
    orders = Order.objects.filter(seller=seller)
    attempted = orders.filter(delivery_attempts__isnull=False).distinct().count()
    refused = (
        orders.filter(delivery_attempts__outcome=DeliveryAttempt.Outcome.REFUSED).distinct().count()
    )
    return {
        "orders_attempted": attempted,
        "orders_refused": refused,
        "refusal_rate_percent": round(100 * refused / attempted) if attempted else 0,
    }
