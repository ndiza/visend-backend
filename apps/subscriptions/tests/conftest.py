import pytest
from django.utils import timezone

from apps.accounts.models import SellerProfile


@pytest.fixture
def approved_seller(seller, admin_user):
    seller.status = SellerProfile.Status.APPROVED
    seller.reviewed_by = admin_user
    seller.reviewed_at = timezone.now()
    seller.save()
    return seller
