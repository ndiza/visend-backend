"""Adaptateur SasPay (DEC-133) : paiement en ligne des abonnements.

Spécifications suivies (afro.tools) : saspay/create_checkout_session et
saspay/get_checkout_session_status (vérifiées en bac à sable le 16/11/2026),
saspay/webhook_payment_completed (rédigée depuis la documentation, pas encore testée).

Règles de sécurité :
- seul le serveur active un abonnement, jamais le retour navigateur ;
- l'avis (webhook) est authentifié par HMAC-SHA256 sur f"{horodatage}.{corps brut}", comparé en
  temps constant, refusé s'il a plus de 5 minutes ; il sert seulement de signal : l'état du
  paiement est ensuite relu chez SasPay avec notre clé (source de vérité) ;
- une clé de test sur l'adresse de production est refusée : api.saspay.me débite de vrai
  argent même avec une clé sk_test_ (constaté par afro.tools, confirmé par SasPay).
Aucune clé n'est écrite dans le code : tout vient des variables d'environnement.
"""

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger("visend.saspay")

SANDBOX_URL = "https://sandbox-api.saspay.me"
PRODUCTION_URL = "https://api.saspay.me"
MAX_WEBHOOK_AGE_SECONDS = 300


class SaspayUnavailableError(Exception):
    """Paiement en ligne non configuré, mal configuré, ou SasPay injoignable."""


def is_configured() -> bool:
    return bool(settings.SASPAY_API_KEY and settings.SASPAY_WEBHOOK_SECRET)


def _base_url() -> str:
    base_url = settings.SASPAY_BASE_URL.rstrip("/")
    if not base_url.startswith("https://"):  # jamais file:// ni http:// vers le prestataire
        raise SaspayUnavailableError("Adresse SasPay invalide (HTTPS obligatoire).")
    if base_url == PRODUCTION_URL and settings.SASPAY_API_KEY.startswith("sk_test_"):
        raise SaspayUnavailableError(
            "Clé de test sur l'adresse de production SasPay : refusé (débiterait de vrai argent)."
        )
    return base_url


def _call(method: str, path: str, body: dict | None = None) -> dict:
    if not is_configured():
        raise SaspayUnavailableError("Paiement en ligne non configuré.")
    request = urllib.request.Request(  # noqa: S310 (schéma vérifié par _base_url)
        f"{_base_url()}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {settings.SASPAY_API_KEY}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            data = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="replace")
        logger.warning("SasPay a refusé la demande %s %s : %s %s", method, path, exc.code, detail)
        raise SaspayUnavailableError("SasPay a refusé la demande.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        logger.warning("SasPay injoignable : %s", exc)
        raise SaspayUnavailableError("SasPay est injoignable pour le moment.") from exc
    if not data.get("success"):
        raise SaspayUnavailableError("Réponse SasPay inattendue.")
    return data.get("data") or {}


def create_checkout(
    *, amount_xof: int, reference: str, return_url: str, customer: dict, description: str
) -> dict:
    """Crée une page de paiement hébergée ; renvoie {"link", "session_id"}."""
    data = _call(
        "POST",
        "/api/v1/checkout-sessions/",
        {
            "amount": f"{amount_xof}.00",  # chaîne décimale, jamais un flottant
            "currency": "XOF",
            "country": "SN",
            "description": description,
            "customer_name": customer["name"],
            "customer_email": customer["email"],
            "customer_phone": customer.get("phone", ""),
            "return_url": return_url,
            "metadata": {"reference": reference},
        },
    )
    if not data.get("checkout_url") or not data.get("id"):
        raise SaspayUnavailableError("Réponse SasPay inattendue (pas de page de paiement).")
    return {"link": data["checkout_url"], "session_id": str(data["id"])}


def session_status(session_id: str) -> dict:
    """État relu chez SasPay : {"status", "transaction_status"}. Statuts de `status` (la
    SESSION, pas la transaction) observés en production : PENDING, PAID, FAILED, EXPIRED,
    CANCELLED. `status == "FAILED"` n'est PAS un état terminal : SasPay propose « Réessayer »
    sur la même session même après un FAILED (constaté en production le 12/12/2026) ; seuls
    EXPIRED et CANCELLED le sont (voir `apps.subscriptions.online.reconcile_saspay`)."""
    data = _call("GET", f"/api/v1/checkout-sessions/{urllib.parse.quote(session_id)}/status/")
    return {
        "status": str(data.get("status") or ""),
        "transaction_status": str(data.get("transaction_status") or ""),
        "transaction_id": str(data.get("transaction_id") or ""),
    }


def webhook_is_authentic(headers, raw_body: bytes) -> bool:
    """HMAC-SHA256(secret, f"{timestamp}.{corps brut}") en hexadécimal, horodatage < 5 min."""
    secret = settings.SASPAY_WEBHOOK_SECRET
    signature = headers.get("X-Webhook-Signature") or ""
    timestamp = headers.get("X-Webhook-Timestamp") or ""
    if not secret or not signature or not timestamp:
        return False
    try:
        age = abs(time.time() - int(timestamp))
    except ValueError:
        return False
    if age > MAX_WEBHOOK_AGE_SECONDS:
        return False
    expected = hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature.lower(), expected)
