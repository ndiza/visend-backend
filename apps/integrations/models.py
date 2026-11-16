from django.db import models


class ProviderEvent(models.Model):
    """Notification reçue d'un prestataire (webhook), enregistrée avant tout traitement.

    L'unicité (prestataire, identifiant d'événement) rend le traitement idempotent : un webhook
    rejoué n'a aucun effet (security-architecture §5). La signature est vérifiée avant
    l'enregistrement, par l'adaptateur du prestataire.
    """

    provider = models.CharField(max_length=32)
    event_id = models.CharField(max_length=128)
    event_type = models.CharField(max_length=64)
    payload = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "event_id"], name="provider_event_unique"),
        ]

    def __str__(self):
        return f"{self.provider}:{self.event_id}"
