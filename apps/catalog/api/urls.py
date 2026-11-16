from django.urls import path
from rest_framework.routers import SimpleRouter

from apps.catalog.api.views import SellerMediaDownloadView, SellerProductViewSet

router = SimpleRouter(trailing_slash=False, use_regex_path=False)
router.register("seller/products", SellerProductViewSet, basename="seller-product")

urlpatterns = [
    *router.urls,
    path(
        "seller/products/<uuid:public_id>/media/<uuid:media_id>/download",
        SellerMediaDownloadView.as_view(),
        name="seller-product-media-download",
    ),
]
