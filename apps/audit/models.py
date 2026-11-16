from django.conf import settings
from django.db import models

from apps.core.models import AppendOnlyModel


class AuditEvent(AppendOnlyModel):
    """Journal d'audit métier, en ajout seul (security-architecture §8).

    Couvre notamment : connexions admin, prix et commissions, stock, transitions de commande,
    encaissements, versements, rôles, suspensions et chaque consultation d'une CNI (DEC-75).
    Ne jamais y écrire de secret. Les données personnelles s'y limitent au strict nécessaire.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    action = models.CharField(max_length=64)
    object_type = models.CharField(max_length=64)
    object_id = models.CharField(max_length=64)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["object_type", "object_id"], name="audit_object_idx")]
