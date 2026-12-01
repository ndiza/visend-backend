from django.urls import path
from rest_framework.routers import SimpleRouter

from apps.catalog.api.admin_views import (
    AdminCatalogOverviewView,
    AdminCatalogSettingsView,
    AdminCategoryViewSet,
    AdminMediaView,
    AdminProductViewSet,
)
from apps.catalog.api.public_views import PublicHomeView, PublicProductImageView
from apps.catalog.api.views import (
    SellerCatalogSectionsView,
    SellerMediaDownloadView,
    SellerProductViewSet,
)

router = SimpleRouter(trailing_slash=False, use_regex_path=False)
router.register("seller/products", SellerProductViewSet, basename="seller-product")
router.register("admin/products", AdminProductViewSet, basename="admin-product")
router.register("admin/categories", AdminCategoryViewSet, basename="admin-category")

urlpatterns = [
    path(
        "seller/catalog/sections",
        SellerCatalogSectionsView.as_view(),
        name="seller-catalog-sections",
    ),
    path("public/home", PublicHomeView.as_view(), name="public-home"),
    path(
        "public/products/<uuid:public_id>/image",
        PublicProductImageView.as_view(),
        name="public-product-image",
    ),
    path(
        "admin/settings/catalog", AdminCatalogSettingsView.as_view(), name="admin-catalog-settings"
    ),
    path(
        "admin/catalog/overview", AdminCatalogOverviewView.as_view(), name="admin-catalog-overview"
    ),
    *router.urls,
    path(
        "seller/products/<uuid:public_id>/media/<uuid:media_id>/download",
        SellerMediaDownloadView.as_view(),
        name="seller-product-media-download",
    ),
    path(
        "admin/products/<uuid:public_id>/media/<uuid:media_id>",
        AdminMediaView.as_view(),
        name="admin-product-media-file",
    ),
]
