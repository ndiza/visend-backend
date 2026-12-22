"""Notifications du vendeur (cloche) : lues dans le journal d'audit, jamais inventées.

Isolation : seuls les événements des commandes, versements et abonnement du vendeur connecté.
Le message ne contient ni montant de marge ni donnée d'un autre vendeur.
"""

from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditEvent
from apps.commissions.models import Payout
from apps.core.permissions import IsSeller
from apps.orders.api.serializers import label_for
from apps.orders.models import Dispute, Order

LIMIT = 30

ORDER_ACTIONS = (
    "order.transition",
    "order.delivery_recorded",
    "order.items_missing",
    "order.cancelled_by_admin",
    # DEC-183 : « Livrée et payée » doit prévenir le vendeur comme les autres étapes.
    "order.quick_settled",
)
PAYOUT_ACTIONS = ("payout.succeeded", "payout.failed")

_Rows = inline_serializer(
    name="SellerNotification",
    many=True,
    fields={
        "id": serializers.IntegerField(),
        "kind": serializers.ChoiceField(["order", "payout", "subscription", "dispute"]),
        "title": serializers.CharField(),
        "link": serializers.CharField(),
        "amount_xof": serializers.IntegerField(allow_null=True),
        "created_at": serializers.DateTimeField(),
    },
)


def seller_notifications(seller) -> list[dict]:
    orders = {str(o.public_id): o for o in Order.objects.filter(seller=seller)}
    payouts = {str(pk) for pk in Payout.objects.filter(seller=seller).values_list("pk", flat=True)}
    disputes = {
        str(d.public_id): d for d in Dispute.objects.filter(seller=seller).select_related("order")
    }
    events = (
        AuditEvent.objects.filter(
            object_type="orders.order", object_id__in=list(orders), action__in=ORDER_ACTIONS
        )
        | AuditEvent.objects.filter(
            object_type="commissions.payout", object_id__in=list(payouts), action__in=PAYOUT_ACTIONS
        )
        | AuditEvent.objects.filter(
            object_type="orders.dispute",
            object_id__in=[str(d) for d in disputes],
            action="dispute.closed",
        )
        | AuditEvent.objects.filter(
            object_type="accounts.sellerprofile",
            object_id=str(seller.public_id),
            action="subscription.activated",
        )
    ).order_by("-created_at", "-id")[:LIMIT]

    rows = []
    for event in events:
        after = event.after or {}
        row = {"id": event.id, "amount_xof": None, "created_at": event.created_at}
        if event.object_type == "orders.order":
            order = orders[event.object_id]
            row.update(kind="order", link=f"/app/commandes/{order.public_id}")
            if event.action == "order.transition" and after.get("status"):
                step = label_for(after["status"], order.is_dakar)
                row["title"] = f"Commande {order.code} : {step}"
            elif event.action == "order.delivery_recorded":
                row["title"] = f"Commande {order.code} : livraison enregistrée"
            elif event.action == "order.quick_settled":
                row["title"] = f"Commande {order.code} : livrée et payée"
            elif event.action == "order.items_missing":
                row["title"] = f"Commande {order.code} : un produit manque, votre choix est attendu"
            else:
                row["title"] = f"Commande {order.code} annulée"
        elif event.object_type == "commissions.payout":
            succeeded = event.action == "payout.succeeded"
            row.update(
                kind="payout",
                link="/app/commissions",
                title="Versement envoyé" if succeeded else "Versement non abouti",
                amount_xof=after.get("amount_xof") if succeeded else None,
            )
        elif event.object_type == "orders.dispute":
            dispute = disputes[event.object_id]
            verdict = "résolu" if after.get("status") == "resolved" else "refusé"
            row.update(
                kind="dispute",
                link="/app/litiges",
                title=f"Litige sur la commande {dispute.order.code} : {verdict}",
            )
        else:
            level = after.get("level")
            row.update(
                kind="subscription",
                link="/app/abonnement",
                title=f"Abonnement Niveau {level} activé" if level else "Abonnement activé",
            )
        rows.append(row)
    return rows


class SellerNotificationsView(APIView):
    """Les 30 derniers événements du vendeur connecté, du plus récent au plus ancien."""

    permission_classes = [IsSeller]

    @extend_schema(responses=_Rows)
    def get(self, request):
        return Response(seller_notifications(request.user.seller_profile))
