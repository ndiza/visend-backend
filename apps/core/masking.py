"""Masquage des données personnelles affichées ou journalisées (security-architecture §8).

Un numéro de téléphone ou une adresse e-mail ne doivent jamais apparaître en clair dans un
e-mail d'alerte, le journal d'audit ou un écran vendeur, sauf là où la donnée complète est
strictement nécessaire (ex. coordonnées de versement vues par l'admin).
"""

import re


def mask_phone(phone: str) -> str:
    """« +221770000022 » → « 77 ••• •• 22 » (regroupement sénégalais 2-3-2-2, DEC-158).

    Les deux premiers et les deux derniers chiffres du numéro national restent visibles ;
    le reste est masqué. Numéro trop court ou vide : masqué entièrement."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("221") and len(digits) > 9:
        digits = digits[-9:]
    if len(digits) != 9:
        return "•" * max(len(digits), 3)
    first, last = digits[:2], digits[-2:]
    return f"{first} {'•' * 3} {'•' * 2} {last}"


def mask_email(email: str) -> str:
    """« awa.diop@gmail.com » → « a•••@gmail.com »."""
    email = email or ""
    local, _, domain = email.partition("@")
    if not domain:
        return "•••"
    first = local[0] if local else ""
    return f"{first}•••@{domain}"
