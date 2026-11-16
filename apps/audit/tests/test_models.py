import pytest

from apps.audit.models import AuditEvent
from apps.core.models import AppendOnlyError


def test_audit_events_cannot_be_modified_or_deleted(admin_user, seller):
    """security-architecture §8 : journal d'audit non modifiable (ex. consultation d'une CNI)."""
    event = AuditEvent.objects.create(
        actor=admin_user,
        action="id_document.viewed",
        object_type="seller_profile",
        object_id=str(seller.public_id),
    )

    event.action = "rien"
    with pytest.raises(AppendOnlyError):
        event.save()
    with pytest.raises(AppendOnlyError):
        event.delete()
    assert AuditEvent.objects.count() == 1
