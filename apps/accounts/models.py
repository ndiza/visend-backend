from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Utilisateur VISEND.

    Prérequis technique : Django recommande un modèle personnalisé dès la première migration.
    Aucun champ métier n'est ajouté ici avant validation (rôle, profil vendeur : Phase 4,
    voir docs/database/database-design.md et PD-21).
    """

    class Meta:
        db_table = "accounts_user"
