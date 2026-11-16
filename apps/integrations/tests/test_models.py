import pytest
from django.db import IntegrityError, transaction

from apps.integrations.models import ProviderEvent


@pytest.mark.django_db
def test_a_replayed_webhook_is_stored_only_once():
    """security-architecture §5 : webhooks idempotents."""
    ProviderEvent.objects.create(
        provider="bictorys", event_id="evt-1", event_type="charge.succeeded", payload={}
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        ProviderEvent.objects.create(
            provider="bictorys", event_id="evt-1", event_type="charge.succeeded", payload={}
        )


@pytest.mark.django_db
def test_the_same_event_id_from_another_provider_is_distinct():
    ProviderEvent.objects.create(provider="bictorys", event_id="evt-1", event_type="x", payload={})
    ProviderEvent.objects.create(provider="wave", event_id="evt-1", event_type="x", payload={})

    assert ProviderEvent.objects.count() == 2
