from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import SimpleRouter

from apps.accounts.api.urls import urlpatterns as account_urls
from apps.audit.admin_views import AdminJournalView
from apps.catalog.api.urls import urlpatterns as catalog_urls
from apps.commissions.api.urls import urlpatterns as commission_urls
from apps.core.views import healthz
from apps.logistics.api.admin_views import AdminCityViewSet, AdminZoneViewSet
from apps.logistics.api.views import SellerDeliveryCityListView
from apps.messaging.api.announcements import (
    AdminAnnouncementViewSet,
    SellerAnnouncementsView,
)
from apps.messaging.api.views import (
    AdminConversationsView,
    AdminConversationView,
    AdminUnreadView,
    MessageAttachmentFileView,
    MessageFileView,
    SellerMessagesStatusView,
    SellerMessagesView,
    SellerUnreadView,
)
from apps.orders.api.urls import urlpatterns as order_urls
from apps.subscriptions.api.admin_views import (
    AdminPlansView,
    AdminSellerSubscriptionsView,
    AdminSubscriptionListView,
    AdminTrainingLinkViewSet,
)
from apps.subscriptions.api.views import (
    BictorysWebhookView,
    MoneyfusionWebhookView,
    SaspayWebhookView,
    SellerAccessView,
    SellerCheckoutView,
    SellerPaymentSyncView,
    SellerSubscriptionHistoryView,
    SellerSubscriptionOptionsView,
    SellerTrainingLinksView,
    SellerWelcomeSeenView,
)

city_router = SimpleRouter(trailing_slash=False, use_regex_path=False)
city_router.register("admin/announcements", AdminAnnouncementViewSet, basename="admin-announcement")
city_router.register("admin/cities", AdminCityViewSet, basename="admin-city")
city_router.register("admin/delivery-zones", AdminZoneViewSet, basename="admin-delivery-zone")
city_router.register(
    "admin/training-links", AdminTrainingLinkViewSet, basename="admin-training-link"
)

# Endpoints métier (docs/api/api-specification.md).
api_v1: list = [
    path("seller/access", SellerAccessView.as_view(), name="seller-access"),
    path(
        "seller/subscriptions",
        SellerSubscriptionHistoryView.as_view(),
        name="seller-subscriptions",
    ),
    path(
        "seller/subscriptions/options",
        SellerSubscriptionOptionsView.as_view(),
        name="seller-subscription-options",
    ),
    path(
        "seller/subscriptions/checkout",
        SellerCheckoutView.as_view(),
        name="seller-subscription-checkout",
    ),
    path("webhooks/bictorys", BictorysWebhookView.as_view(), name="bictorys-webhook"),
    path("webhooks/saspay", SaspayWebhookView.as_view(), name="saspay-webhook"),
    path("webhooks/moneyfusion", MoneyfusionWebhookView.as_view(), name="moneyfusion-webhook"),
    path("seller/welcome/seen", SellerWelcomeSeenView.as_view(), name="seller-welcome-seen"),
    path(
        "seller/subscriptions/sync",
        SellerPaymentSyncView.as_view(),
        name="seller-subscription-sync",
    ),
    path("admin/plans", AdminPlansView.as_view(), name="admin-plans"),
    path("admin/subscriptions", AdminSubscriptionListView.as_view(), name="admin-subscriptions"),
    path("seller/announcements", SellerAnnouncementsView.as_view(), name="seller-announcements"),
    path("seller/messages", SellerMessagesView.as_view(), name="seller-messages"),
    path("seller/messages/unread", SellerUnreadView.as_view(), name="seller-messages-unread"),
    path(
        "seller/messages/status", SellerMessagesStatusView.as_view(), name="seller-messages-status"
    ),
    path("admin/conversations", AdminConversationsView.as_view(), name="admin-conversations"),
    path(
        "admin/conversations/<uuid:public_id>/messages",
        AdminConversationView.as_view(),
        name="admin-conversation",
    ),
    path("admin/messages/unread", AdminUnreadView.as_view(), name="admin-messages-unread"),
    path("messages/<uuid:public_id>/file", MessageFileView.as_view(), name="message-file"),
    path(
        "messages/files/<uuid:public_id>",
        MessageAttachmentFileView.as_view(),
        name="message-attachment-file",
    ),
    path("seller/training-links", SellerTrainingLinksView.as_view(), name="seller-training-links"),
    path("admin/journal", AdminJournalView.as_view(), name="admin-journal"),
    path(
        "admin/sellers/<uuid:public_id>/subscriptions",
        AdminSellerSubscriptionsView.as_view(),
        name="admin-seller-subscriptions",
    ),
    path(
        "seller/delivery-cities",
        SellerDeliveryCityListView.as_view(),
        name="seller-delivery-cities",
    ),
    *account_urls,
    *catalog_urls,
    *order_urls,
    *commission_urls,
    *city_router.urls,
]

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("api/v1/", include((api_v1, "api"), namespace="v1")),
    path(settings.DJANGO_ADMIN_URL, admin.site.urls),
]

if settings.API_DOCS_ENABLED:
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    ]
