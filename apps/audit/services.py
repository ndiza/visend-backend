"""Écriture du journal d'audit (security-architecture §8). Jamais de secret ni de mot de passe."""

from apps.audit.models import AuditEvent


def record(actor, action: str, obj, *, before: dict | None = None, after: dict | None = None):
    """Ajoute une ligne au journal (objet identifié par son identifiant public s'il en a un)."""
    object_id = str(getattr(obj, "public_id", None) or obj.pk)
    return AuditEvent.objects.create(
        actor=actor,
        action=action,
        object_type=obj._meta.label_lower,
        object_id=object_id,
        before=before,
        after=after,
    )
