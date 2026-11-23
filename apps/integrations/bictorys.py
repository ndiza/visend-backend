"""Adaptateur Bictorys (DEC-124) : paiement en ligne des abonnements.

Spécifications suivies (afro.tools, vérifiées en production) : bictorys/create_charge
(paiement hébergé, sans payment_type → page Bictorys où le vendeur choisit Wave, Orange Money
ou carte) et bictorys/webhook_payment_completed (avis de paiement).

Règles de sécurité :
- seule la notification serveur (webhook) active un abonnement, jamais le retour navigateur ;
- l'avis est authentifié par HMAC si Bictorys l'envoie, sinon par la clé X-Secret-Key, toujours
  comparée en temps constant ;
- le montant et la devise sont recontrôlés contre notre propre enregistrement.
Aucune clé n'est écrite dans le code : tout vient des variables d'environnement.
"""

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.request

from django.conf import settings

logger = logging.getLogger("visend.bictorys")

SANDBOX_URL = "https://api.test.bictorys.com"
MAX_WEBHOOK_AGE_MS = 300_000  # HMAC : on refuse un avis vieux de plus de 5 minutes


class BictorysUnavailableError(Exception):
    """Paiement en ligne non configuré (clé absente) ou Bictorys injoignable."""


def is_configured() -> bool:
    return bool(settings.BICTORYS_API_KEY and settings.BICTORYS_WEBHOOK_SECRET)


def create_checkout(
    *, amount_xof: int, reference: str, success_url: str, error_url: str, customer: dict
) -> dict:
    """Crée un paiement hébergé et renvoie {"link", "charge_id"} (réponse HTTP 202 attendue)."""
    if not is_configured():
        raise BictorysUnavailableError("Paiement en ligne non configuré.")
    body = json.dumps(
        {
            "amount": amount_xof,
            "currency": "XOF",
            "country": "SN",
            "paymentReference": reference,
            "merchantReference": reference,
            "successRedirectUrl": success_url,
            "errorRedirectUrl": error_url,
            "customerObject": customer,
        }
    ).encode()
    base_url = settings.BICTORYS_BASE_URL.rstrip("/")
    if not base_url.startswith("https://"):  # jamais file:// ni http:// vers le prestataire
        raise BictorysUnavailableError("Adresse Bictorys invalide (HTTPS obligatoire).")
    request = urllib.request.Request(  # noqa: S310 (schéma vérifié juste au-dessus)
        f"{base_url}/pay/v1/charges",
        data=body,
        method="POST",
        headers={"X-Api-Key": settings.BICTORYS_API_KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            data = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="replace")
        logger.warning("Bictorys a refusé la création du paiement : %s %s", exc.code, detail)
        raise BictorysUnavailableError("Bictorys a refusé la demande de paiement.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        logger.warning("Bictorys injoignable : %s", exc)
        raise BictorysUnavailableError("Bictorys est injoignable pour le moment.") from exc
    if not data.get("link"):
        raise BictorysUnavailableError("Réponse Bictorys inattendue (pas de lien de paiement).")
    return {"link": data["link"], "charge_id": data.get("chargeId", "")}


def webhook_is_authentic(headers, raw_body: bytes) -> bool:
    """HMAC-SHA256(secret, f"{timestamp}.{corps}") si présent, sinon X-Secret-Key."""
    secret = settings.BICTORYS_WEBHOOK_SECRET
    if not secret:
        return False
    signature = headers.get("X-Webhook-Signature")
    timestamp = headers.get("X-Webhook-Timestamp")
    if signature and timestamp:
        try:
            age = abs(time.time() * 1000 - int(timestamp))
        except ValueError:
            return False
        if age > MAX_WEBHOOK_AGE_MS:
            return False
        expected = hmac.new(
            secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(signature, expected)
    received = headers.get("X-Secret-Key") or ""
    return hmac.compare_digest(received.encode(), secret.encode())
