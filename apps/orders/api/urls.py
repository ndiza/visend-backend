from rest_framework.routers import SimpleRouter

from apps.orders.api.views import SellerOrderViewSet

router = SimpleRouter(trailing_slash=False, use_regex_path=False)
router.register("seller/orders", SellerOrderViewSet, basename="seller-order")

urlpatterns = router.urls
