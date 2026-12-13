from django.urls import path
from rest_framework.routers import SimpleRouter

from apps.accounts.api import views
from apps.accounts.api.admin_views import AdminSellerViewSet
from apps.accounts.api.staff import AdminStaffViewSet

router = SimpleRouter(trailing_slash=False, use_regex_path=False)
router.register("admin/sellers", AdminSellerViewSet, basename="admin-seller")
router.register("admin/staff", AdminStaffViewSet, basename="admin-staff")

urlpatterns = [
    path("auth/csrf", views.CsrfView.as_view(), name="auth-csrf"),
    path("auth/signup", views.SignupView.as_view(), name="auth-signup"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/me", views.MeView.as_view(), name="auth-me"),
    path("auth/email/confirm", views.EmailConfirmView.as_view(), name="auth-email-confirm"),
    path("auth/email/resend", views.EmailResendView.as_view(), name="auth-email-resend"),
    path("auth/password/forgot", views.PasswordForgotView.as_view(), name="auth-password-forgot"),
    path("auth/password/reset", views.PasswordResetView.as_view(), name="auth-password-reset"),
    path("seller/payout-account", views.SellerPayoutAccountView.as_view(), name="seller-payout"),
    path(
        "seller/payout-account/change",
        views.SellerPayoutAccountChangeView.as_view(),
        name="seller-payout-change",
    ),
    path(
        "seller/payout-account/change/resend",
        views.SellerPayoutAccountChangeResendView.as_view(),
        name="seller-payout-change-resend",
    ),
    path(
        "seller/payout-account/change/confirm",
        views.SellerPayoutAccountChangeConfirmView.as_view(),
        name="seller-payout-change-confirm",
    ),
    path("auth/phone/resend", views.PhoneResendView.as_view(), name="auth-phone-resend"),
    path("auth/phone/verify", views.PhoneVerifyView.as_view(), name="auth-phone-verify"),
    path(
        "seller/profile/verification",
        views.SellerVerificationDocumentsView.as_view(),
        name="seller-verification-documents",
    ),
    path(
        "seller/suspension-appeal",
        views.SellerSuspensionAppealView.as_view(),
        name="seller-suspension-appeal",
    ),
    *router.urls,
]
