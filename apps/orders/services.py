"""Écritures métier des commandes (backend-architecture §2 : services transactionnels).

Règles appliquées :
- DEC-21, DEC-23 : seuls les produits visibles pour le niveau du vendeur sont commandables.
- DEC-41 : plusieurs produits par commande, une ligne par produit.
- DEC-66 : stock réservé dès la création ; commande refusée si le stock est insuffisant.
- DEC-64 : étapes et enchaînements autorisés ; historique en ajout seul.
- DEC-65 : le vendeur annule tant que la commande est Nouvelle ou Confirmée ; ensuite l'admin.
- DEC-69 : le stock réservé est libéré à l'annulation ou au retour au dépôt, jamais à l'échec.
- DEC-70, DEC-75, DEC-80 : pas de commande hors abonnement, compte non validé ou suspendu.
"""

from dataclasses import dataclass, field
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.catalog.models import Product
from apps.catalog.selectors import visible_products_for
from apps.inventory.models import StockMovement
from apps.logistics.models import DeliveryCity
from apps.orders.models import Order, OrderItem, OrderStatusEvent
from apps.subscriptions.selectors import catalog_access_for, trial_used

S = Order.Status

# DEC-64 : enchaînements autorisés entre les étapes.
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    S.NEW: {S.CONFIRMED, S.CANCELLED},
    S.CONFIRMED: {S.PREPARING, S.CANCELLED, S.AWAITING_SELLER},
    S.PREPARING: {S.SHIPPING, S.CANCELLED, S.AWAITING_SELLER},
    # DEC-99 : seul le choix du vendeur fait sortir de cette étape (voir seller_missing_choice).
    S.AWAITING_SELLER: {S.PREPARING, S.CANCELLED},
    S.SHIPPING: {S.DELIVERED, S.DELIVERY_FAILED},
    S.DELIVERY_FAILED: {S.SHIPPING, S.RETURNED},
    S.DELIVERED: {S.PAID},
    S.PAID: {S.COMMISSION_PAID},
    S.CANCELLED: set(),
    S.RETURNED: set(),
    S.COMMISSION_PAID: set(),
}
SELLER_CANCELLABLE = {S.NEW, S.CONFIRMED}  # DEC-65
ADMIN_CANCELLABLE = {S.NEW, S.CONFIRMED, S.PREPARING}  # avant l'expédition


class OrderError(Exception):
    """Erreur métier, traduite en réponse API par la couche api/ (format standard)."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class OrderLineRequest:
    product_public_id: UUID
    quantity: int


@dataclass
class CustomerInfo:
    """Client final (DEC-67)."""

    name: str
    phone: str
    address: str
    landmark: str
    phone_2: str = ""
    comment: str = ""
    preferred_delivery_slot: str = ""


@dataclass
class CreateOrderResult:
    order: Order
    created: bool = True
    warnings: list[str] = field(default_factory=list)


def _check_lines(lines: list[OrderLineRequest]) -> list[UUID]:
    if not lines:
        raise OrderError("empty_order", "Ajoutez au moins un produit.")
    public_ids = [line.product_public_id for line in lines]
    if len(set(public_ids)) != len(public_ids):
        raise OrderError(
            "duplicate_product", "Un même produit apparaît deux fois : indiquez une quantité."
        )
    if any(line.quantity < 1 for line in lines):
        raise OrderError("invalid_quantity", "La quantité doit être d'au moins 1.")
    return public_ids


def _active_city(delivery_city_id: int) -> DeliveryCity:
    city = (
        DeliveryCity.objects.select_related("zone")
        .filter(pk=delivery_city_id, is_active=True)
        .first()
    )
    if city is None:
        raise OrderError("unknown_city", "Ville de livraison inconnue.")
    return city


def transport_fee_for(city: DeliveryCity) -> int:
    """DEC-134, DEC-135 : tarif de la zone du lieu (quartier de Dakar ou forfait hors Dakar),
    payé par le client en plus des produits."""
    return city.zone.fee_xof


@dataclass
class QuoteLine:
    product: Product
    quantity: int

    @property
    def price_xof(self) -> int:
        return self.product.price_xof * self.quantity

    @property
    def commission_xof(self) -> int:
        return self.product.commission_xof * self.quantity  # DEC-45 : par exemplaire


@dataclass
class OrderQuote:
    """Récapitulatif avant validation (SC-14, DEC-55). Ne crée rien et ne réserve rien."""

    lines: list[QuoteLine]
    city: DeliveryCity | None

    @property
    def products_xof(self) -> int:
        return sum(line.price_xof for line in self.lines)

    @property
    def transport_xof(self) -> int | None:
        return None if self.city is None else transport_fee_for(self.city)

    @property
    def to_announce_xof(self) -> int:
        return self.products_xof + (self.transport_xof or 0)

    @property
    def expected_commission_xof(self) -> int:
        return sum(line.commission_xof for line in self.lines)

    @property
    def shortages(self) -> dict[str, dict[str, int]]:
        return {
            str(line.product.public_id): {
                "requested": line.quantity,
                "available": line.product.stock_available,
            }
            for line in self.lines
            if line.quantity > line.product.stock_available
        }


def quote_order(
    *, seller: SellerProfile, lines: list[OrderLineRequest], delivery_city_id: int | None
) -> OrderQuote:
    """Mêmes montants que la commande créée, calculés par le serveur (aucun calcul côté écran).

    Les produits hors niveau sont traités comme inexistants (DEC-23). Le stock est indiqué, pas
    réservé : la création de commande le vérifie à nouveau.
    """
    public_ids = _check_lines(lines)
    city = None if delivery_city_id is None else _active_city(delivery_city_id)
    products = {
        p.public_id: p for p in visible_products_for(seller).filter(public_id__in=public_ids)
    }
    missing = [str(pid) for pid in public_ids if pid not in products]
    if missing:
        raise OrderError("unknown_product", "Produit introuvable.", {"products": missing})
    return OrderQuote(
        lines=[QuoteLine(products[line.product_public_id], line.quantity) for line in lines],
        city=city,
    )


def create_order(
    *,
    seller: SellerProfile,
    lines: list[OrderLineRequest],
    customer: CustomerInfo,
    delivery_city_id: int,
    client_confirmed: bool,
    idempotency_key: UUID | None = None,
) -> CreateOrderResult:
    # DEC-104, DEC-110 : le vendeur a appelé son client, qui confirme. Pas d'étape séparée.
    if client_confirmed is not True:
        raise OrderError(
            "client_confirmation_required",
            "Appelez le client et cochez « J'ai appelé le client, il confirme ».",
        )
    if idempotency_key is not None:
        existing = Order.objects.filter(seller=seller, idempotency_key=idempotency_key).first()
        if existing is not None:
            return CreateOrderResult(order=existing, created=False)

    access = catalog_access_for(seller)
    if not access.can_order:
        raise OrderError(
            "ordering_not_allowed",
            "Vous ne pouvez pas commander pour le moment.",
            {"reason": access.reason},
        )
    public_ids = _check_lines(lines)
    city = _active_city(delivery_city_id)

    try:
        with transaction.atomic():
            if access.subscription_state == "trial":
                # DEC-119 : une seule vente d'essai, même si deux envois arrivent ensemble.
                SellerProfile.objects.select_for_update().get(pk=seller.pk)
                if trial_used(seller):
                    raise OrderError(
                        "ordering_not_allowed",
                        "Votre essai gratuit est terminé : choisissez un abonnement.",
                        {"reason": "trial_used"},
                    )
            # Verrou sur les lignes de stock, dans un ordre stable pour éviter les interblocages.
            products = {
                p.public_id: p
                for p in visible_products_for(seller)
                .filter(public_id__in=public_ids)
                .select_for_update()
                .order_by("id")
            }
            missing = [str(pid) for pid in public_ids if pid not in products]
            if missing:
                # Abus n° 2 : un produit hors niveau est traité comme inexistant (DEC-23).
                raise OrderError("unknown_product", "Produit introuvable.", {"products": missing})

            shortages = {
                str(line.product_public_id): {
                    "requested": line.quantity,
                    "available": products[line.product_public_id].stock_available,
                }
                for line in lines
                if line.quantity > products[line.product_public_id].stock_available
            }
            if shortages:
                raise OrderError(
                    "insufficient_stock", "Stock insuffisant.", {"products": shortages}
                )

            order = Order.objects.create(
                seller=seller,
                plan_level_at_creation=access.level,
                customer_name=customer.name,
                customer_phone=customer.phone,
                customer_phone_2=customer.phone_2,
                customer_address=customer.address,
                customer_landmark=customer.landmark,
                customer_comment=customer.comment,
                preferred_delivery_slot=customer.preferred_delivery_slot,
                delivery_city=city,
                is_dakar=city.is_dakar,
                transport_fee_xof=transport_fee_for(city),
                idempotency_key=idempotency_key,
                client_confirmed_at=timezone.now(),
            )
            for line in lines:
                product = products[line.product_public_id]
                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=line.quantity,
                    unit_price_xof=product.price_xof,
                    unit_commission_xof=product.commission_xof,
                    unit_purchase_price_xof=product.purchase_price_xof,
                )
                Product.objects.filter(pk=product.pk).update(
                    stock_available=F("stock_available") - line.quantity
                )
                StockMovement.objects.create(
                    product=product,
                    delta=-line.quantity,
                    reason=StockMovement.Reason.RESERVATION,
                    order=order,
                    author=seller.user,
                )
            OrderStatusEvent.objects.create(
                order=order, from_status="", to_status=S.NEW, actor=seller.user
            )
    except IntegrityError:
        # Deux requêtes simultanées avec la même clé : la seconde renvoie la commande créée.
        if idempotency_key is not None:
            existing = Order.objects.filter(seller=seller, idempotency_key=idempotency_key).first()
            if existing is not None:
                return CreateOrderResult(order=existing, created=False)
        raise
    return CreateOrderResult(order=order)


def _release_reserved_stock(order: Order, actor, reason: str) -> None:
    for item in order.items.select_related("product").order_by("product_id"):
        Product.objects.filter(pk=item.product_id).update(
            stock_available=F("stock_available") + item.effective_quantity
        )
        if not item.effective_quantity:
            continue  # tous les exemplaires manquaient : rien à remettre (DEC-99)
        StockMovement.objects.create(
            product_id=item.product_id,
            delta=item.effective_quantity,
            reason=reason,
            order=order,
            author=actor,
        )


def transition(order: Order, to_status: str, *, actor) -> Order:
    """Change l'étape d'une commande si l'enchaînement est autorisé (DEC-64)."""
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if to_status not in ALLOWED_TRANSITIONS[locked.status]:
            raise OrderError(
                "invalid_transition",
                "Cette étape n'est pas possible depuis l'étape actuelle.",
                {"from": locked.status, "to": to_status},
            )
        if to_status == S.CANCELLED:
            _release_reserved_stock(locked, actor, StockMovement.Reason.RELEASE)
        elif to_status == S.RETURNED:
            # DEC-69 : colis revenu au dépôt. Les produits gardés par le client en cas de
            # livraison partielle sont traités à l'étape de livraison (A4).
            _release_reserved_stock(locked, actor, StockMovement.Reason.RETURN)
        OrderStatusEvent.objects.create(
            order=locked, from_status=locked.status, to_status=to_status, actor=actor
        )
        locked.status = to_status
        locked.save(update_fields=["status", "updated_at"])
    order.refresh_from_db()
    return order


def cancel_order_by_seller(seller: SellerProfile, order: Order) -> Order:
    """DEC-65 : annulation par le vendeur, tant que la commande est Nouvelle ou Confirmée.

    DEC-80, DEC-163 : un vendeur suspendu garde un historique en lecture seule ; seul
    l'admin décide, au cas par cas, du sort des commandes en cours.
    """
    if order.seller_id != seller.pk:
        raise OrderError("not_found", "Commande introuvable.")
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise OrderError("account_suspended", "Votre compte est suspendu.")
    if order.status not in SELLER_CANCELLABLE:
        raise OrderError(
            "cancellation_not_allowed",
            "La commande est déjà en préparation : seul Access Digital Groupe"
            " peut encore l'annuler.",
            {"status": order.status},
        )
    return transition(order, S.CANCELLED, actor=seller.user)


def cancel_order_by_admin(order: Order, *, admin) -> Order:
    """DEC-65 : l'admin annule à toute étape avant l'expédition (ex. rupture, DEC-42)."""
    if order.status not in ADMIN_CANCELLABLE:
        raise OrderError(
            "cancellation_not_allowed",
            "La commande est déjà expédiée : elle ne peut plus être annulée.",
            {"status": order.status},
        )
    return transition(order, S.CANCELLED, actor=admin)


def mark_missing_items(order: Order, *, admin, missing: dict[UUID, int]) -> Order:
    """DEC-99 : l'admin constate des exemplaires introuvables avant l'expédition.

    Ils étaient réservés à la commande, donc déjà hors du stock disponible : ils n'y
    reviendront jamais (ni à l'annulation, ni au retour). La commande attend le choix du
    vendeur. La trace est une ligne du journal, avec les quantités.
    """
    from apps.audit.services import record

    if not missing or any(q < 1 for q in missing.values()):
        raise OrderError("invalid_missing", "Indiquez au moins un exemplaire manquant.")
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status not in (S.CONFIRMED, S.PREPARING):
            raise OrderError(
                "invalid_transition",
                "Un produit manquant se signale avant l'expédition (confirmée ou en préparation).",
                {"status": locked.status},
            )
        items = {i.product.public_id: i for i in locked.items.select_related("product")}
        unknown = [str(p) for p in missing if p not in items]
        if unknown:
            raise OrderError(
                "unknown_product", "Produit absent de la commande.", {"products": unknown}
            )
        for public_id, qty in missing.items():
            item = items[public_id]
            if qty > item.effective_quantity:
                raise OrderError(
                    "invalid_missing",
                    "Plus d'exemplaires manquants que commandés.",
                    {"product": str(public_id), "remaining": item.effective_quantity},
                )
            item.quantity_missing += qty
            item.save(update_fields=["quantity_missing"])
            # Trace sur la fiche produit : ces exemplaires réservés n'existaient pas.
            record(
                admin,
                "product.units_missing",
                item.product,
                after={"quantity": qty, "order_customer": locked.customer_name},
            )
        record(
            admin,
            "order.items_missing",
            locked,
            before={"status": locked.status},
            after={
                "status": S.AWAITING_SELLER,
                "missing": {items[p].product.name: q for p, q in missing.items()},
            },
        )
    return transition(order, S.AWAITING_SELLER, actor=admin)


SELLER_CHOICES = ("send_rest", "cancel")


def seller_missing_choice(seller: SellerProfile, order: Order, choice: str) -> Order:
    """DEC-99 : le vendeur envoie le reste, ou annule toute la commande.

    DEC-80, DEC-163 : même règle de lecture seule qu'à l'annulation pour un vendeur suspendu.
    """
    from apps.audit.services import record

    if order.seller_id != seller.pk:
        raise OrderError("not_found", "Commande introuvable.")
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise OrderError("account_suspended", "Votre compte est suspendu.")
    if choice not in SELLER_CHOICES:
        raise OrderError("invalid_choice", "Choix inconnu.")
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status != S.AWAITING_SELLER:
            raise OrderError("no_choice_expected", "Aucun choix n'est attendu pour cette commande.")
        if choice == "send_rest" and not any(i.effective_quantity for i in locked.items.all()):
            raise OrderError(
                "nothing_left", "Tous les produits manquent : la commande ne peut qu'être annulée."
            )
        record(seller.user, "order.seller_choice", locked, after={"choice": choice})
    target = S.PREPARING if choice == "send_rest" else S.CANCELLED
    return transition(order, target, actor=seller.user)
