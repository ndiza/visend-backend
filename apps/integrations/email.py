"""Envoi des e-mails transactionnels (DEC-116 ; prestataire : DEC-128).

Le prestataire est branché par SMTP standard (variables EMAIL_*) : on peut en changer sans
toucher au code. Chaque message part en texte et en HTML aux couleurs de la marque.
Un échec d'envoi ne fait jamais échouer l'inscription ni la demande de mot de passe :
il est journalisé, et le vendeur peut redemander le lien.
"""

import logging
import smtplib

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger("visend.email")

BRAND_NAME = "Access Digital Groupe"


def send_action_email(
    *, to: str, subject: str, greeting: str, intro: str, action_label: str, link: str, outro: str
) -> bool:
    """Envoie un e-mail avec un bouton d'action. Renvoie False si l'envoi a échoué."""
    text = f"{greeting}\n\n{intro}\n{link}\n\n{outro}"
    message = EmailMultiAlternatives(subject, text, settings.DEFAULT_FROM_EMAIL, [to])
    html = render_to_string(  # échappement automatique des textes et du lien
        "emails/action.html",
        {
            "brand": BRAND_NAME,
            "greeting": greeting,
            "intro": intro,
            "action_label": action_label,
            "link": link,
            "outro": outro,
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
