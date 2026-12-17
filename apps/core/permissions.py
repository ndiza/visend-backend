"""Permissions par rôle (security-architecture §3)."""

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission


class EmailNotVerified(PermissionDenied):
    """DEC-175 : une session déjà ouverte avant la confirmation de l'adresse ne doit pas
    pouvoir continuer à utiliser l'espace vendeur (ex. un onglet resté ouvert)."""

    default_detail = "Confirmez d'abord votre adresse e-mail."
    default_code = "email_not_verified"


class IsSeller(BasePermission):
    """Vendeur connecté, avec un profil vendeur et l'adresse e-mail confirmée (DEC-175).
    Un admin n'accède pas aux routes /seller/*."""

    def has_permission(self, request, view):
        user = request.user
        if not (
            user
            and user.is_authenticated
            and user.role == "seller"
            and hasattr(user, "seller_profile")
        ):
            return False
        if user.seller_profile.email_verified_at is None:
            raise EmailNotVerified()
        return True


class IsAdminRole(BasePermission):
    """Administrateur VISEND (rôle admin). Un vendeur sur /admin/* reçoit 403 (escalade)."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role == "admin" and user.is_active)


def is_team(user) -> bool:
    """Admin ou employé actif (DEC-156)."""
    return bool(
        user and user.is_authenticated and user.role in ("admin", "staff") and user.is_active
    )


def is_staff_member(user) -> bool:
    """Employé (DEC-156) : jamais de chiffre financier, jamais d'action sur l'argent."""
    return bool(user and user.is_authenticated and user.role == "staff")


class IsTeam(BasePermission):
    """Admin ou employé (DEC-156) : tâches du quotidien (commandes, livraisons, produits et
    stock, messagerie, litiges). Tout le reste reste réservé à l'admin (IsAdminRole)."""

    def has_permission(self, request, view):
        return is_team(request.user)
