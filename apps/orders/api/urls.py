from django.urls import path
from rest_framework.routers import SimpleRouter

from apps.orders.api.admin_home import (
    AdminDashboardView,
    AdminIndicatorsView,
    AdminStatsTimelineView,
    AdminStatsTopView,
    ReceivingAccountsView,
)
from apps.orders.api.admin_views import AdminOrderViewSet
from apps.orders.api.disputes import (
    AdminCloseDisputeView,
    AdminDisputesView,
    SellerDisputesView,
)
from apps.orders.api.seller_indicators import SellerIndicatorsView
from apps.orders.api.seller_notifications import SellerNotificationsView
from apps.orders.api.views import SellerOrderViewSet

router = SimpleRouter(trailing_slash=False, use_regex_path=False)
router.register("seller/orders", SellerOrderViewSet, basename="seller-order")
router.register("admin/orders", AdminOrderViewSet, basename="admin-order")

urlpatterns = [
    *router.urls,
    path("admin/dashboard", AdminDashboardView.as_view(), name="admin-dashboard"),
    path("admin/indicators", AdminIndicatorsView.as_view(), name="admin-indicators"),
    path("admin/stats/timeline", AdminStatsTimelineView.as_view(), name="admin-stats-timeline"),
    path("admin/stats/top", AdminStatsTopView.as_view(), name="admin-stats-top"),
    path("seller/indicators", SellerIndicatorsView.as_view(), name="seller-indicators"),
    path("seller/disputes", SellerDisputesView.as_view(), name="seller-disputes"),
    path("admin/disputes", AdminDisputesView.as_view(), name="admin-disputes"),
    path(
        "admin/disputes/<uuid:public_id>/close",
        AdminCloseDisputeView.as_view(),
        name="admin-dispute-close",
    ),
    path("seller/notifications", SellerNotificationsView.as_view(), name="seller-notifications"),
    path(
        "admin/settings/receiving-accounts",
        ReceivingAccountsView.as_view(),
        name="admin-receiving-accounts",
    ),
]
