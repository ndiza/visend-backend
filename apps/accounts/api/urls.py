from django.urls import path

from apps.accounts.api import views

urlpatterns = [
    path("auth/csrf", views.CsrfView.as_view(), name="auth-csrf"),
    path("auth/signup", views.SignupView.as_view(), name="auth-signup"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/me", views.MeView.as_view(), name="auth-me"),
    path("auth/phone/resend", views.PhoneResendView.as_view(), name="auth-phone-resend"),
    path("auth/phone/verify", views.PhoneVerifyView.as_view(), name="auth-phone-verify"),
    path(
        "seller/profile/verification",
        views.SellerVerificationDocumentsView.as_view(),
        name="seller-verification-documents",
    ),
]
