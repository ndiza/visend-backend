from rest_framework import serializers

from apps.accounts.models import SellerProfile
from apps.orders.models import Order, OrderItem
from apps.orders.services import SELLER_CANCELLABLE


def _requesting_seller_is_suspended(context) -> bool:
    """DEC-80, DEC-163 : un vendeur suspendu ne peut plus annuler (lecture seule)."""
    request = context.get("request")
    if request is None:
        return False
    seller = getattr(request.user, "seller_profile", None)
    return seller is not None and seller.status == SellerProfile.Status.SUSPENDED


# DEC-48, DEC-64 : le libellé de l'étape « Livrée » dépend de la zone.
_DELIVERED_LABELS = {True: "Livrée, en attente de remise", False: "Livrée, en attente de paiement"}


def label_for(status: str, is_dakar: bool) -> str:
    if status == Order.Status.DELIVERED:
        return _DELIVERED_LABELS[is_dakar]
    return Order.Status(status).label if status else ""


def status_label(order: Order) -> str:
    return label_for(order.status, order.is_dakar)


# --- Entrée


class OrderLineInputSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=1000)


class CustomerInputSerializer(serializers.Serializer):
    """Client final (DEC-67) : 4 champs obligatoires, 4 facultatifs (DEC-181)."""

    name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=20)
    address = serializers.CharField(max_length=255)
    # DEC-181 : facultatif.
    landmark = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    phone_2 = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    comment = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    preferred_delivery_slot = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default=""
    )


class OrderCreateSerializer(serializers.Serializer):
    items = OrderLineInputSerializer(many=True, allow_empty=False)
    customer = CustomerInputSerializer()
    delivery_city_id = serializers.IntegerField()
    client_confirmed = serializers.BooleanField(
        help_text="« J'ai appelé le client, il confirme » : obligatoire (DEC-110)"
    )


class OrderQuoteInputSerializer(serializers.Serializer):
    items = OrderLineInputSerializer(many=True, allow_empty=False)
    delivery_city_id = serializers.IntegerField(required=False, allow_null=True, default=None)


# --- Sortie


class OrderQuoteSerializer(serializers.Serializer):
    """Récapitulatif avant validation (SC-14). Tous les montants viennent du serveur."""

    lines = serializers.SerializerMethodField()
    city = serializers.SerializerMethodField()
    products_xof = serializers.IntegerField()
    transport_xof = serializers.IntegerField(allow_null=True)
    to_announce_xof = serializers.IntegerField()
    expected_commission_xof = serializers.IntegerField()
    shortages = serializers.DictField()

    def get_lines(self, quote) -> list[dict]:
        return [
            {
                "product_id": str(line.product.public_id),
                "product_name": line.product.name,
                "quantity": line.quantity,
                "unit_price_xof": line.product.price_xof,
                "unit_commission_xof": line.product.commission_xof,
                "stock_available": line.product.stock_available,
                "price_xof": line.price_xof,
                "commission_xof": line.commission_xof,
            }
            for line in quote.lines
        ]

    def get_city(self, quote) -> dict | None:
        if quote.city is None:
            return None
        return {"id": quote.city.pk, "name": quote.city.name, "is_dakar": quote.city.is_dakar}


class OrderItemSerializer(serializers.ModelSerializer):
    product_id = serializers.UUIDField(source="product.public_id", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            "product_id",
            "product_name",
            "quantity",
            "quantity_kept",
            "quantity_missing",
            "quantity_returned",
            "unit_price_xof",
            "unit_commission_xof",
        ]


class SellerOrderSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    status_label = serializers.SerializerMethodField()
    is_partially_delivered = serializers.BooleanField(read_only=True)
    can_cancel = serializers.SerializerMethodField()
    customer = serializers.SerializerMethodField()
    delivery = serializers.SerializerMethodField()
    items = OrderItemSerializer(many=True, read_only=True)
    totals = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "code",
            "status",
            "status_label",
            "is_partially_delivered",
            "can_cancel",
            "missing_choice_expected",
            "customer",
            "delivery",
            "items",
            "totals",
            "created_at",
            "client_confirmed_at",
        ]

    def get_status_label(self, order) -> str:
        return status_label(order)

    def get_can_cancel(self, order) -> bool:
        if _requesting_seller_is_suspended(self.context):
            return False
        return order.status in SELLER_CANCELLABLE

    missing_choice_expected = serializers.SerializerMethodField()

    def get_missing_choice_expected(self, order) -> bool:
        """DEC-99 : un produit manque, le vendeur doit choisir la suite."""
        return order.status == Order.Status.AWAITING_SELLER

    def get_customer(self, order) -> dict:
        return {
            "name": order.customer_name,
            "phone": order.customer_phone,
            "phone_2": order.customer_phone_2,
            "address": order.customer_address,
            "landmark": order.customer_landmark,
            "comment": order.customer_comment,
            "preferred_delivery_slot": order.preferred_delivery_slot,
        }

    def get_delivery(self, order) -> dict:
        return {
            "city": order.delivery_city.name,
            "is_dakar": order.is_dakar,
            "transport_fee_xof": order.transport_fee_xof,
        }

    def get_totals(self, order) -> dict:
        """DEC-55 : total exact à annoncer ; DEC-45 : commission par exemplaire.

        Une fois la livraison saisie, seuls les exemplaires gardés comptent : le client ne paie
        que ce qu'il garde (DEC-43) et la commission porte sur les exemplaires gardés (DEC-45).
        Le transport hors de Dakar reste dû en entier (DEC-51).
        """
        items = list(order.items.all())
        delivered = bool(items) and all(i.quantity_kept is not None for i in items)

        def units(item):
            return item.quantity_kept if delivered else item.effective_quantity

        products = sum(i.unit_price_xof * units(i) for i in items)
        return {
            "products_xof": products,
            "transport_xof": order.transport_fee_xof,
            "to_announce_xof": products + order.transport_fee_xof,
            "expected_commission_xof": sum(i.unit_commission_xof * units(i) for i in items),
            "counts_kept_only": delivered,
        }


class SellerOrderDetailSerializer(SellerOrderSerializer):
    history = serializers.SerializerMethodField()
    commission = serializers.SerializerMethodField()

    class Meta(SellerOrderSerializer.Meta):
        fields = [*SellerOrderSerializer.Meta.fields, "history", "commission"]

    def get_commission(self, order) -> dict | None:
        """Commission créée à l'encaissement : montant, retenue éventuelle, échéance (DEC-63)."""
        commission = getattr(order, "commission", None)
        if commission is None:
            return None
        return {
            "amount_xof": commission.amount_xof,
            "deducted_xof": commission.deducted_xof,
            "net_xof": commission.net_xof,
            "due_at": commission.due_at,
            "status": commission.status,
            "status_label": commission.get_status_display(),
        }

    def get_history(self, order) -> list[dict]:
        # P-06 : `.all()` (jamais `.order_by()`) pour rester sur la relation prefetchée,
        # déjà triée par `Prefetch` dans les deux `get_queryset` (vendeur et admin).
        return [
            {
                "from": e.from_status,
                "to": e.to_status,
                "label": label_for(e.to_status, order.is_dakar),
                "at": e.created_at,
            }
            for e in order.status_events.all()
        ]
