"""Permissions par rôle (security-architecture §3)."""

from rest_framework.permissions import BasePermission


class IsSeller(BasePermission):
    """Vendeur connecté, avec un profil vendeur. Un admin n'accède pas aux routes /seller/*."""

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.role == "seller"
            and hasattr(user, "seller_profile")
        )


class IsAdminRole(BasePermission):
    """Administrateur VISEND (rôle admin). Un vendeur sur /admin/* reçoit 403 (escalade)."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role == "admin" and user.is_active)
