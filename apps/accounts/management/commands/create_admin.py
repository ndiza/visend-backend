"""Crée un administrateur VISEND (rôle « admin »), avec un mot de passe aléatoire affiché une fois.

`createsuperuser` ne suffit pas : il ne donne pas le rôle « admin » exigé par l'API (/admin/*).
Le mot de passe n'est écrit nulle part : il n'apparaît qu'une fois, dans la sortie de la commande.
"""

import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError

PASSWORD_BYTES = 18  # environ 24 caractères


class Command(BaseCommand):
    help = "Crée un administrateur VISEND et affiche son mot de passe une seule fois."

    def add_arguments(self, parser):
        parser.add_argument("username", help="Identifiant interne (lettres, pas un numéro)")
        parser.add_argument("--email", required=True, help="Adresse e-mail de connexion (DEC-116)")

    def handle(self, *args, username, email, **options):
        User = get_user_model()
        username = username.strip()
        if not username or not any(c.isalpha() for c in username):
            # Un identifiant fait uniquement de chiffres serait pris pour un numéro de vendeur.
            raise CommandError("L'identifiant doit contenir au moins une lettre.")
        if User.objects.filter(username=username).exists():
            raise CommandError(f"Le compte « {username} » existe déjà : rien n'a été modifié.")
        email = email.strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise CommandError(f"L'adresse « {email} » est déjà utilisée : rien n'a été modifié.")
        password = secrets.token_urlsafe(PASSWORD_BYTES)
        candidate = User(username=username)
        validate_password(password, user=candidate)
        User.objects.create_user(
            username=username,
            email=email,
            password=password,
            role=User.Role.ADMIN,
            is_staff=False,  # l'admin Django reste réservé aux superutilisateurs
        )
        self.stdout.write(self.style.SUCCESS(f"Administrateur « {username} » créé."))
        self.stdout.write(f"Mot de passe (affiché une seule fois, notez-le) : {password}")
