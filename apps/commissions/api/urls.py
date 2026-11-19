from django.urls import path
from rest_framework.routers import SimpleRouter

from apps.commissions.api.views import (
    AdminCommissionViewSet,
    AdminPayoutViewSet,
    SellerCommissionSummaryView,
    SellerCommissionTimelineView,
    SellerCommissionViewSet,
    SellerPayoutViewSet,
)

router = SimpleRouter(trailing_slash=False, use_regex_path=False)
router.register("admin/commissions", AdminCommissionViewSet, basename="admin-commission")
router.register("admin/payouts", AdminPayoutViewSet, basename="admin-payout")
router.register("seller/commissions", SellerCommissionViewSet, basename="seller-commission")
router.register("seller/payouts", SellerPayoutViewSet, basename="seller-payout")

urlpatterns = [
    path(
        "seller/commissions/summary",
        SellerCommissionSummaryView.as_view(),
        name="seller-commission-summary",
    ),
    path(
        "seller/commissions/timeline",
        SellerCommissionTimelineView.as_view(),
        name="seller-commission-timeline",
    ),
    *router.urls,
]
