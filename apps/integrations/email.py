"""Envoi des e-mails transactionnels (DEC-116 ; prestataire : DEC-128).

Le prestataire est branché par SMTP standard (variables EMAIL_*) : on peut en changer sans
toucher au code. Chaque message part en texte et en HTML aux couleurs de la marque.
Un échec d'envoi ne fait jamais échouer l'inscription ni la demande de mot de passe :
il est journalisé, et le vendeur peut redemander le lien.
"""

import logging
import re
import smtplib

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger("visend.email")

BRAND_NAME = "Access Digital Groupe"
# Pied de page (E2, E3 : rapport marque du 22/12/2026). Même adresse que les pages publiques
# (visend-frontend/src/features/public/legalContent.tsx) : pas une règle métier, une constante
# de présentation.
CONTACT_EMAIL = "contact@accessdigitalgroupe.com"


def send_action_email(
    *,
    to: str,
    subject: str,
    greeting: str,
    intro: str,
    action_label: str,
    link: str,
    outro: str,
    paragraphs: tuple[str, ...] = (),
    steps: tuple[str, ...] = (),
    steps_title: str = "",
) -> bool:
    """Envoie un e-mail avec un bouton d'action. Renvoie False si l'envoi a échoué.

    `paragraphs` (après l'introduction) et `steps` (liste numérotée) sont facultatifs.
    Un texte inséré dans `subject` (ex. le nom d'un vendeur) peut contenir des retours à la
    ligne : ils sont remplacés par une espace pour ne jamais lever `BadHeaderError`
    (injection d'en-tête) et perdre l'e-mail."""
    subject = re.sub(r"[\r\n]+", " ", subject).strip()
    body = [intro, *paragraphs]
    if steps:
        body.append("\n".join([steps_title, *(f"{i}. {s}" for i, s in enumerate(steps, 1))]))
    text = f"{greeting}\n\n" + "\n\n".join(body) + f"\n\n{link}\n\n{outro}"
    message = EmailMultiAlternatives(subject, text, settings.DEFAULT_FROM_EMAIL, [to])
    support_whatsapp = settings.SUPPORT_WHATSAPP_NUMBER
    html = render_to_string(  # échappement automatique des textes et du lien
        "emails/action.html",
        {
            "brand": BRAND_NAME,
            "greeting": greeting,
            "intro": intro,
            "action_label": action_label,
            "link": link,
            "outro": outro,
            "paragraphs": paragraphs,
            "steps": steps,
            "steps_title": steps_title,
            "frontend_url": settings.FRONTEND_URL,
            "contact_email": CONTACT_EMAIL,
            "site_domain": "accessdigitalgroupe.com",
            "support_whatsapp": f"+{support_whatsapp}" if support_whatsapp else "",
        },
    )
    message.attach_alternative(html, "text/html")
    try:
        message.send()
    except (smtplib.SMTPException, OSError):
        # Ni l'adresse ni le lien dans les journaux : le lien donne accès au compte.
        logger.exception("Échec de l'envoi d'un e-mail : %s", subject)
        return False
    return True
