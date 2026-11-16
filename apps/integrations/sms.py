"""Envoi de SMS derrière une interface remplaçable (DEC-75 ; prestataire à choisir : PD-45).

Le prestataire sera branché ici sans toucher aux règles métier (backend-architecture §7).
"""

import logging

from django.conf import settings

logger = logging.getLogger("visend.sms")


class SmsUnavailableError(Exception):
    """Aucun prestataire SMS n'est configuré : l'envoi est impossible."""


class ConsoleSmsSender:
    """Développement local et tests : le message est écrit dans les logs, rien n'est envoyé."""

    sent: list[tuple[str, str]] = []  # consultable par les tests

    def send(self, phone: str, message: str) -> None:
        ConsoleSmsSender.sent.append((phone, message))
        logger.info("SMS (console, non envoyé) à %s : %s", phone, message)


class DisabledSmsSender:
    """Production tant que PD-45 n'est pas tranchée : tout envoi est refusé."""

    def send(self, phone: str, message: str) -> None:
        raise SmsUnavailableError("Aucun prestataire SMS n'est configuré (PD-45).")


_BACKENDS = {"console": ConsoleSmsSender, "disabled": DisabledSmsSender}


def get_sms_sender():
    try:
        return _BACKENDS[settings.SMS_BACKEND]()
    except KeyError as exc:
        raise SmsUnavailableError(f"SMS_BACKEND inconnu : {settings.SMS_BACKEND}") from exc
