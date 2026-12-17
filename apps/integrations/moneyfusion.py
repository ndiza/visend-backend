"""Adaptateur MoneyFusion (DEC-169) : paiement en ligne des abonnements.

DEC-178 : frais MoneyFusion ajoutés au moment du paiement (le réglage dans le compte
MoneyFusion seul n'a pas suffi, le 14/12 la plateforme n'a reçu que 9 603 F sur 9 900 F). Le
total envoyé à MoneyFusion (``total_with_fee_xof``) couvre le montant dû et les frais, pour
qu'Access Digital Groupe reçoive bien le montant entier.

Spécification suivie : documentation publique docs.moneyfusion.net/fr/webapi, lue le
12/12/2026 — NON vérifiée en conditions réelles (aucun appel réel n'a été fait). Rien n'a été
inventé au-delà de ce texte ; voir PD-66 pour les points encore ouverts (frais, moyens actifs,
adresse d'API réelle).

Règles de sécurité :
- l'avis (webhook) MoneyFusion n'est pas signé : il ne sert jamais que de signal (seul le champ
  `tokenPay` est utilisé, voir `apps.subscriptions.online`) ; l'état de chaque paiement est
  toujours relu chez MoneyFusion (`GET /paiementNotif/{token}`, source de vérité) avant toute
  activation ;
- l'adresse d'API (`MONEYFUSION_API_URL`) est un secret propre au compte marchand (pas de clé
  séparée) : elle n'est jamais journalisée, ni dans les messages d'erreur ;
- les montants sont des entiers XOF, jamais des flottants.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger("visend.moneyfusion")

STATUS_URL_PREFIX = "https://pay.moneyfusion.net/paiementNotif/"


class MoneyfusionUnavailableError(Exception):
    """Paiement en ligne non configuré, mal configuré, ou MoneyFusion injoignable."""


def is_configured() -> bool:
    return bool(settings.MONEYFUSION_API_URL)


def _api_url() -> str:
    api_url = settings.MONEYFUSION_API_URL.rstrip("/")
    if not api_url.startswith("https://"):  # jamais file:// ni http:// vers le prestataire
        raise MoneyfusionUnavailableError("Adresse MoneyFusion invalide (HTTPS obligatoire).")
    return api_url


def parse_amount_xof(value) -> int | None:
    """Convertit un montant renvoyé par MoneyFusion (chaîne ou nombre) en entier XOF, ou None
    si la valeur est absente, invalide, ou a une partie décimale non nulle (jamais traitée
    comme un montant entier approché)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not text:
            return None
        try:
            if "." in text:
                as_float = float(text)
                return int(as_float) if as_float.is_integer() else None
            return int(text)
        except ValueError:
            return None
    return None


FEE_BASIS_POINTS_MIN = 0
FEE_BASIS_POINTS_MAX = 2_000  # 20 % : au-delà, presque certainement une faute de réglage


def fee_basis_points() -> int:
    """Taux de frais MoneyFusion, en points de base (1/100 de %), réglable sans changer le
    code (DEC-178, ``MONEYFUSION_FEE_BASIS_POINTS``). Toujours dans 0..2000 (0 à 20 %) : hors
    plage, le contrôle système ``visend.E001`` (``apps.integrations.checks``) bloque le
    démarrage — jamais vérifié ici en silence."""
    return int(settings.MONEYFUSION_FEE_BASIS_POINTS)


def total_with_fee_xof(amount_due_xof: int) -> int:
    """Total à envoyer à MoneyFusion pour qu'Access Digital Groupe reçoive bien
    ``amount_due_xof`` (DEC-178) : total = montant dû ÷ (1 − taux), arrondi au franc
    supérieur. Division entière uniquement, jamais de flottant. Taux à 0 : total = montant dû,
    sans cas particulier (la formule le donne déjà). Hors de 0..2000, ``visend.E001`` empêche
    normalement d'arriver ici ; si c'est quand même le cas (réglage changé sans redémarrage),
    échec explicite plutôt qu'un repli silencieux sur un montant inventé."""
    amount_due_xof = int(amount_due_xof)
    basis_points = fee_basis_points()
    if not FEE_BASIS_POINTS_MIN <= basis_points <= FEE_BASIS_POINTS_MAX:
        raise ValueError(
            "MONEYFUSION_FEE_BASIS_POINTS hors plage (0 à 2000) : "
            f"{basis_points}. Voir le contrôle système visend.E001."
        )
    numerator = amount_due_xof * 10_000
    denominator = 10_000 - basis_points
    return -(-numerator // denominator)  # division entière, arrondie au franc supérieur


def fee_xof(amount_due_xof: int) -> int:
    """Frais de paiement ajoutés (DEC-178) : différence entre le total envoyé à MoneyFusion
    et le montant dû."""
    return total_with_fee_xof(amount_due_xof) - int(amount_due_xof)


def create_checkout(
    *,
    amount_xof: int,
    reference: str,
    return_url: str,
    webhook_url: str,
    customer: dict,
    description: str,
) -> dict:
    """Crée une page de paiement hébergée ; renvoie {"link", "token"}."""
    if not is_configured():
        raise MoneyfusionUnavailableError("Paiement en ligne non configuré.")
    body = {
        "totalPrice": int(amount_xof),  # entier, jamais un flottant
        "article": [{description: int(amount_xof)}],
        "numeroSend": str(customer.get("phone", "")),
        "nomclient": customer.get("name", ""),
        "personal_Info": [{"reference": reference}],
        "return_url": return_url,
        "webhook_url": webhook_url,
    }
    request = urllib.request.Request(  # noqa: S310 (schéma vérifié par _api_url)
        _api_url(),
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            data = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="replace")
        logger.warning("MoneyFusion a refusé la demande de paiement : %s %s", exc.code, detail)
        raise MoneyfusionUnavailableError("MoneyFusion a refusé la demande.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        logger.warning("MoneyFusion injoignable : %s", exc)
        raise MoneyfusionUnavailableError("MoneyFusion est injoignable pour le moment.") from exc
    if not data.get("statut") or not data.get("token") or not data.get("url"):
        raise MoneyfusionUnavailableError(
            "Réponse MoneyFusion inattendue (pas de page de paiement)."
        )
    return {"link": str(data["url"]), "token": str(data["token"])}


def payment_status(token: str) -> dict:
    """État relu chez MoneyFusion : {"status", "amount"}. `status` est l'une des valeurs
    documentées (`pending`, `failure`, `no paid`, `paid`) ou "" si la réponse ne correspond pas
    à la forme attendue — traité partout comme non payé, jamais comme payé. `amount` est
    l'entier XOF renvoyé (`Montant`), ou None si absent/invalide (voir `parse_amount_xof`)."""
    request = urllib.request.Request(  # noqa: S310 (adresse fixe du prestataire, pas un secret)
        f"{STATUS_URL_PREFIX}{urllib.parse.quote(token)}", method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            data = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="replace")
        logger.warning("MoneyFusion a refusé la relecture : %s %s", exc.code, detail)
        raise MoneyfusionUnavailableError("MoneyFusion a refusé la relecture.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        logger.warning("MoneyFusion injoignable : %s", exc)
        raise MoneyfusionUnavailableError("MoneyFusion est injoignable pour le moment.") from exc
    inner = data.get("data") if isinstance(data, dict) else None
    inner = inner if isinstance(inner, dict) else {}
    status = inner.get("statut")
    return {
        "status": status if isinstance(status, str) else "",
        "amount": parse_amount_xof(inner.get("Montant")),
        # Observé en production le 14/12/2026 : `Montant` est ce que reçoit le marchand,
        # `frais` ce que garde MoneyFusion (9 603 + 297 pour un paiement Wave de 9 900).
        "fees": parse_amount_xof(inner.get("frais")),
        "method": str(inner.get("moyen") or ""),
    }
