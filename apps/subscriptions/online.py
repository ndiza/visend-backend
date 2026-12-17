"""Paiement en ligne des abonnements (DEC-124 Bictorys, DEC-133 SasPay, DEC-169 MoneyFusion).

Le prestataire actif est choisi par PAYMENT_PROVIDER (« bictorys », « saspay » ou
« moneyfusion »). Depuis DEC-169, MoneyFusion remplace SasPay en production ; SasPay et
Bictorys restent branchés en réserve, inactifs.
1. Le vendeur choisit un niveau : on crée un abonnement « en attente » (sans échéance,
   DEC-161) et son paiement « en attente », puis la page de paiement du prestataire (Wave,
   Orange Money, carte).
2. Le prestataire nous avise (webhook authentifié ou simple signal, enregistré une seule
   fois) :
   - Bictorys : montant et devise de l'avis recontrôlés, puis activation ;
   - SasPay : l'avis n'est qu'un signal ; l'état de chaque paiement en attente est relu chez
     SasPay avec notre clé (source de vérité) avant activation.
   - MoneyFusion : l'avis n'est pas signé (aucune signature documentée) ; il n'est qu'un
     signal, et seulement si son `tokenPay` correspond à un paiement MoneyFusion en attente.
     L'état est alors relu chez MoneyFusion (`paiementNotif/{token}`, source de vérité), et le
     montant recontrôlé, avant toute activation.
   - DEC-168 : même niveau, renouvellement enchaîné à la fin de la période payée la plus
     lointaine (DEC-124) ; niveau supérieur, effet immédiat jusqu'à la même échéance (avance
     comprise), seule la différence de prix pour le temps restant est due ; niveau inférieur,
     le niveau actuel est gardé jusqu'à la fin de la période payée la plus lointaine puis le
     niveau inférieur démarre au prix plein (``periods.py``) ; sinon (premier abonnement,
     abonnement coupé), un mois, tout de suite.
   - H-16 : un paiement « en attente » créé avant la mise en ligne de ce lot, avec une
     échéance déjà fixée selon l'ancienne règle DEC-130, est activé selon ces termes (branche
     historique transitoire, supprimée dans une version suivante).
   - B1 (relecture) : le devis annoncé (type, niveau de départ) est mémorisé sur l'abonnement
     en attente. Si l'état a changé entre le devis et la confirmation (ex. une autre montée de
     niveau confirmée pendant que ce lien de paiement attendait), et que le calcul à jour
     remplacerait une période que le devis n'annonçait pas, rien n'est remplacé : l'argent est
     pris, la demande est annulée, l'admin est prévenu (même schéma que `upgrade_too_late`).
   - Incident du 14/12/2026 : un changement de `PAYMENT_PROVIDER` ne doit jamais laisser un
     paiement en attente de l'ancien prestataire sans relecture (sinon DEC-166 bloque le
     vendeur indéfiniment). `reconcile_pending_payments` relit donc CHAQUE prestataire
     configuré (SasPay et/ou MoneyFusion), pas seulement celui actif : `start_checkout` (avant
     de refuser pour DEC-166), la commande planifiée `reconcile_saspay_payments` et la
     synchronisation vendeur (`POST /seller/subscriptions/sync`) s'appuient dessus. Bictorys
     n'est pas concerné (webhook, jamais relu).
Le retour du navigateur n'active jamais rien (il peut être falsifié).
"""

import uuid
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import SellerProfile
from apps.audit.services import record
from apps.integrations import bictorys, moneyfusion, saspay
from apps.integrations.email import send_action_email
from apps.integrations.models import ProviderEvent
from apps.subscriptions.models import Subscription, SubscriptionPayment, SubscriptionPlan
from apps.subscriptions.periods import (
    DOWNGRADE,
    RENEW,
    apply_period,
    current_for_planning,
    plan_period,
    quote,
)
from apps.subscriptions.services import SubscriptionError, has_pending_payment
from apps.subscriptions.welcome import schedule_welcome_email

PROVIDER = "bictorys"  # nom historique, gardé pour les paiements Bictorys
BICTORYS, SASPAY, MONEYFUSION = "bictorys", "saspay", "moneyfusion"
SASPAY_RECONCILE_WINDOW_DAYS = 2  # paiements en attente relus chez SasPay
MONEYFUSION_RECONCILE_WINDOW_DAYS = 2  # paiements en attente relus chez MoneyFusion


def active_provider() -> str:
    if settings.PAYMENT_PROVIDER == MONEYFUSION:
        return MONEYFUSION
    if settings.PAYMENT_PROVIDER == SASPAY:
        return SASPAY
    return BICTORYS


def is_available() -> bool:
    """Le paiement en ligne est-il proposé ? (sinon, l'interface propose WhatsApp)"""
    provider = active_provider()
    if provider == MONEYFUSION:
        return moneyfusion.is_configured()
    if provider == SASPAY:
        return saspay.is_configured()
    return bictorys.is_configured()


def fee_quote_for(amount_due_xof: int) -> tuple[int, int]:
    """(frais, total) pour payer ``amount_due_xof`` en ligne maintenant, avec le prestataire
    actif (DEC-178). Seul MoneyFusion facture des frais ; 0 sinon, ou si le paiement en ligne
    n'est pas disponible (aucun frais annoncé pour un moyen qui ne sera pas proposé)."""
    if active_provider() == MONEYFUSION and moneyfusion.is_configured():
        total = moneyfusion.total_with_fee_xof(amount_due_xof)
        return total - amount_due_xof, total
    return 0, int(amount_due_xof)


def start_checkout(seller: SellerProfile, level: int) -> str:
    """Crée la demande de paiement d'un mois au niveau choisi ; renvoie le lien Bictorys."""
    if seller.status == SellerProfile.Status.SUSPENDED:
        raise SubscriptionError("account_suspended", "Votre compte est suspendu.")
    plan = SubscriptionPlan.objects.filter(level=level, is_active=True).first()
    if plan is None:
        raise SubscriptionError("unknown_level", "Niveau inconnu.")
    provider = active_provider()
    if not is_available():
        raise SubscriptionError(
            "online_payment_unavailable", "Le paiement en ligne n'est pas encore disponible."
        )
    now = timezone.now()
    if has_pending_payment(seller, now):
        # DEC-166 : relit d'abord chez chaque prestataire configuré (pas seulement le
        # prestataire actif — un paiement « en attente » laissé par un ancien prestataire,
        # après un changement de PAYMENT_PROVIDER, doit pouvoir se clôturer ou s'activer, sinon
        # il bloque indéfiniment le vendeur). Appel réseau hors transaction.
        reconcile_pending_payments(seller)
    offer = quote(seller, plan, now)
    if offer.amount_due_xof <= 0:
        raise SubscriptionError("unknown_level", "Ce changement de niveau n'est pas possible.")
    reference = str(uuid.uuid4())
    with transaction.atomic():
        # DEC-166 (PD-64, choix C) : un seul paiement en attente à la fois par vendeur. Le
        # verrou sur le vendeur empêche deux demandes simultanées de passer toutes les deux.
        SellerProfile.objects.select_for_update().filter(pk=seller.pk).first()
        if has_pending_payment(seller, now):
            raise SubscriptionError(
                "payment_pending",
                "Un paiement d'abonnement est déjà en cours. Terminez-le sur la page de "
                "paiement ou attendez son expiration avant d'en lancer un autre.",
            )
        subscription = Subscription.objects.create(
            seller=seller,
            plan=plan,
            price_xof=offer.amount_due_xof,
            status=Subscription.Status.PENDING,
            # DEC-161 : plus d'échéance fixée au départ, quel que soit le type de changement.
            # Le début et la fin de la période se déterminent à la confirmation (H-14).
            # B1 : devis mémorisé pour détecter un état différent à la confirmation.
            quoted_kind=offer.kind,
            quoted_current_level=offer.current_level,
        )
        # DEC-178 : MoneyFusion seul facture des frais, ajoutés au montant dû (le total est ce
        # qui lui est envoyé) ; SasPay/Bictorys n'en ont pas dans le code (DEC-171 : réglé côté
        # compte MoneyFusion, pas ici, pour SasPay). ``fee_quote_for`` est aussi ce que l'API de
        # devis affiche au vendeur (``SellerSubscriptionOptionsView``) : l'affiché et
        # l'encaissé passent par le même calcul, jamais deux formules qui pourraient diverger.
        total_xof = fee_xof_value = None
        if provider == MONEYFUSION:
            fee_xof_value, total_xof = fee_quote_for(offer.amount_due_xof)
        payment = SubscriptionPayment.objects.create(
            subscription=subscription,
            provider=provider,
            provider_reference=reference,
            amount_xof=offer.amount_due_xof,
            fee_xof=fee_xof_value,
            total_xof=total_xof,
        )
    back = f"{settings.FRONTEND_URL}/app/abonnement"
    if provider == MONEYFUSION:
        try:
            checkout = moneyfusion.create_checkout(
                # DEC-178 : le total (montant dû + frais) est envoyé à MoneyFusion, pas
                # seulement le montant dû, pour qu'Access Digital Groupe reçoive ce dernier
                # en entier.
                amount_xof=total_xof,
                reference=reference,
                return_url=f"{back}?paiement=ok",
                # Aucune adresse publique du backend n'existe dans les réglages (vérifié dans
                # config/settings) : on réutilise FRONTEND_URL, même domaine en production,
                # comme SasPay le fait pour return_url. À confirmer en conditions réelles.
                webhook_url=f"{settings.FRONTEND_URL}/api/v1/webhooks/moneyfusion",
                customer={"name": seller.full_name, "phone": seller.phone},
                description=f"Abonnement Access Digital Groupe - Niveau {plan.level}",
            )
        except moneyfusion.MoneyfusionUnavailableError as exc:
            _close(reference, failed=True, provider=MONEYFUSION)
            raise SubscriptionError("online_payment_unavailable", str(exc)) from exc
        # Le jeton MoneyFusion devient la référence : c'est lui qu'on relit chez MoneyFusion.
        payment.provider_reference = checkout["token"]
        payment.save(update_fields=["provider_reference", "updated_at"])
        return checkout["link"]
    if provider == SASPAY:
        try:
            checkout = saspay.create_checkout(
                amount_xof=offer.amount_due_xof,
                reference=reference,
                return_url=f"{back}?paiement=ok",
                customer={
                    "name": seller.full_name,
                    "email": seller.user.email or "",
                    "phone": seller.phone,
                },
                description=f"Abonnement Access Digital Groupe - Niveau {plan.level}",
            )
        except saspay.SaspayUnavailableError as exc:
            _close(reference, failed=True, provider=SASPAY)
            raise SubscriptionError("online_payment_unavailable", str(exc)) from exc
        # La session SasPay devient la référence : c'est elle qu'on relit chez SasPay.
        payment.provider_reference = checkout["session_id"]
        payment.save(update_fields=["provider_reference", "updated_at"])
        return checkout["link"]
    try:
        checkout = bictorys.create_checkout(
            amount_xof=offer.amount_due_xof,
            reference=reference,
            success_url=f"{back}?paiement=ok",
            error_url=f"{back}?paiement=echec",
            customer={
                "name": seller.full_name,
                "phone": int("".join(c for c in seller.phone if c.isdigit()) or 0),
                "email": seller.user.email or None,
                "country": "SN",
                "locale": "fr-FR",
            },
        )
    except bictorys.BictorysUnavailableError as exc:
        _close(reference, failed=True)
        raise SubscriptionError("online_payment_unavailable", str(exc)) from exc
    return checkout["link"]


def handle_webhook(payload: dict) -> str:
    """Traite un avis Bictorys déjà authentifié. Renvoie ce qui a été fait (journal, tests)."""
    event_id = str(payload.get("id") or "")
    if not event_id:
        return "ignored"
    try:
        with transaction.atomic():
            event = ProviderEvent.objects.create(
                provider=PROVIDER,
                event_id=event_id,
                event_type=str(payload.get("status", "")),
                payload=payload,
            )
    except IntegrityError:
        return "duplicate"  # avis rejoué : aucun effet

    status = payload.get("status")
    reference = str(payload.get("paymentReference") or "")
    if status == "succeeded":

        def matches(payment):  # anti-fraude : montant et devise attendus
            return payload.get("amount") == payment.amount_xof and payload.get("currency") == "XOF"

        outcome = _activate(
            reference, provider=BICTORYS, method=str(payload.get("pspName", "")), check=matches
        )
    elif status in ("failed", "cancelled"):
        outcome = "failed" if _close(reference, failed=True) else "unknown"
    else:
        outcome = "ignored"
    event.processed_at = timezone.now()
    event.save(update_fields=["processed_at"])
    return outcome


def handle_saspay_webhook(payload: dict) -> list[str]:
    """Avis SasPay déjà authentifié : enregistré une fois, puis relecture des paiements."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    event_type = str(payload.get("event") or "")
    event_id = f"{data.get('id') or ''}:{event_type}"
    if not data.get("id") or not event_type.startswith("transaction."):
        return ["ignored"]
    try:
        with transaction.atomic():
            event = ProviderEvent.objects.create(
                provider=SASPAY, event_id=event_id, event_type=event_type, payload=payload
            )
    except IntegrityError:
        return ["duplicate"]  # avis rejoué : aucun effet
    outcomes = reconcile_saspay()
    event.processed_at = timezone.now()
    event.save(update_fields=["processed_at"])
    return outcomes


def reconcile_saspay(seller: SellerProfile | None = None) -> list[str]:
    """Relit chez SasPay chaque paiement en attente récent (d'un vendeur, ou de tous)."""
    since = timezone.now() - timedelta(days=SASPAY_RECONCILE_WINDOW_DAYS)
    pending = SubscriptionPayment.objects.filter(
        provider=SASPAY, status=SubscriptionPayment.Status.PENDING, created_at__gte=since
    )
    if seller is not None:
        pending = pending.filter(subscription__seller=seller)
    outcomes = []
    references = pending.order_by("created_at").values_list("provider_reference", flat=True)[:50]
    for reference in references:
        try:
            state = saspay.session_status(reference)
        except saspay.SaspayUnavailableError:
            outcomes.append("unreachable")
            continue
        if state["status"] == "PAID" and state["transaction_status"] == "SUCCESS":
            outcomes.append(_activate(reference, provider=SASPAY, method=""))
        elif state["status"] in ("EXPIRED", "CANCELLED"):
            # Seul le statut de SESSION (pas `transaction_status`) clôture, et seulement
            # EXPIRED/CANCELLED : `status == "FAILED"` n'est PAS terminal — constaté en
            # production le 12/12/2026, la page SasPay propose « Réessayer » sur la même
            # session même quand l'API renvoie FAILED. Clôturer dans ce cas prendrait le
            # risque qu'un paiement réussi ensuite sur la même session ne soit jamais
            # relu (`reconcile_saspay` ne relit que les paiements PENDING, et `_activate`
            # renverrait `already_processed` sur un paiement déjà FAILED) : l'argent serait
            # pris sans rien activer. Rester `pending` jusqu'à l'expiration ne coûte que de
            # l'affichage côté vendeur.
            outcomes.append(
                "failed" if _close(reference, failed=True, provider=SASPAY) else "unknown"
            )
        else:
            outcomes.append("pending")
    return outcomes


def reconcile_pending_payments(seller: SellerProfile | None = None) -> dict[str, list[str]]:
    """Relit les paiements en attente de CHAQUE prestataire configuré (SasPay, MoneyFusion),
    quel que soit le prestataire actif (``active_provider``) — incident du 14/12/2026 : après
    un passage de ``PAYMENT_PROVIDER=saspay`` à ``moneyfusion``, un paiement SasPay encore en
    attente n'était plus jamais relu et bloquait tout nouveau paiement (DEC-166). Bictorys n'est
    pas concerné : il se clôture par webhook, jamais par relecture. Renvoie les résultats par
    prestataire, pour un message clair (commande planifiée, synchronisation vendeur)."""
    outcomes: dict[str, list[str]] = {}
    if saspay.is_configured():
        outcomes[SASPAY] = reconcile_saspay(seller)
    if moneyfusion.is_configured():
        outcomes[MONEYFUSION] = reconcile_moneyfusion(seller)
    return outcomes


def _quote_is_stale(subscription: Subscription, seller: SellerProfile, now) -> bool:
    """B1, adapté à DEC-168 (relecture du 12/12, bloquants 2 et 3) : vrai si le devis annoncé
    au départ (``start_checkout``) ne correspond plus à l'état à la confirmation. Un paiement
    dont le devis est périmé n'active rien : l'argent est pris, rien n'est activé à sa place,
    l'admin est prévenu pour régulariser.

    Cas 2 (non-régression) : si la période en cours s'est simplement terminée entre le devis
    et la confirmation (ex. échéance à 18 h, confirmation à 18 h 05) alors que le devis était
    déjà au prix plein (``renew``/``downgrade``), ce n'est pas une anomalie — le montant déjà
    payé reste valable pour activer un mois dès maintenant, comme pour un nouvel abonnement.

    Sinon (cas 3) : le devis est recalculé (``quote``) ; périmé si le type a changé (ex. une
    montée programmée entre-temps change le calcul) OU si le montant dû aujourd'hui dépasse ce
    qui a déjà été payé — jamais d'extension gratuite ou sous-payée."""
    current_now = current_for_planning(seller, now)
    origin_level_now = current_now.plan_id if current_now else None
    if origin_level_now is None and subscription.quoted_kind in (RENEW, DOWNGRADE):
        return False
    offer = quote(seller, subscription.plan, now)
    if offer.kind != subscription.quoted_kind:
        return True
    return offer.amount_due_xof > subscription.price_xof


def _notify_payment_needs_manual_review(
    seller: SellerProfile, payment: SubscriptionPayment, subscription: Subscription, reason: str
) -> None:
    """I1 (relecture 2/3) : un paiement a été encaissé mais rien n'a pu être activé (``quote_
    stale`` ou ``upgrade_too_late``). L'argent n'est jamais laissé sans suite : un e-mail part
    à chaque compte admin actif (montant, vendeur, référence, raison, à rembourser ou à
    régulariser à la main) et un e-mail part au vendeur (paiement reçu, sans détail interne).
    Un échec d'envoi ne bloque jamais l'activation déjà décidée : seulement journalisé."""
    from django.contrib.auth import get_user_model

    # DEC-178 : ce que le vendeur a réellement payé (montant dû + frais s'il y en a eu), pas
    # seulement le montant dû — sinon l'admin sous-estime ce qu'il y a à rembourser.
    amount = payment.total_xof if payment.total_xof is not None else payment.amount_xof
    fee_detail = f" (dont {payment.fee_xof} F CFA de frais de paiement)" if payment.fee_xof else ""
    admins = get_user_model().objects.filter(role="admin", is_active=True).exclude(email="")
    for admin in admins:
        sent = send_action_email(
            to=admin.email,
            subject=f"Paiement à régulariser : {seller.full_name}",
            greeting="Bonjour,",
            intro=(
                f"Un paiement de {amount} F CFA{fee_detail} a été encaissé pour "
                f"{seller.full_name} (référence {payment.provider_reference}) mais n'a pas pu "
                f"être activé : {reason}."
            ),
            action_label="Ouvrir la fiche du vendeur",
            link=f"{settings.FRONTEND_URL}/admin/vendeurs/{seller.public_id}",
            outro="À rembourser ou à régulariser à la main.",
        )
        if not sent:
            record(
                None,
                "subscription.manual_review_alert_failed",
                seller,
                after={"to": "admin", "admin_id": admin.pk},
            )
    if seller.user.email:
        sent = send_action_email(
            to=seller.user.email,
            subject="Votre paiement a bien été reçu",
            greeting="Bonjour,",
            intro=(
                f"Votre paiement de {amount} F CFA a bien été reçu ; l'équipe Access Digital "
                "Groupe vous contacte pour le régulariser."
            ),
            action_label="Ouvrir mon espace",
            link=f"{settings.FRONTEND_URL}/app/abonnement",
            outro="Une question ? Écrivez-nous sur WhatsApp depuis votre espace.",
        )
        if not sent:
            record(None, "subscription.manual_review_alert_failed", seller, after={"to": "seller"})


def _notify_fee_rate_too_low(
    *,
    seller: SellerProfile,
    amount_due_xof: int,
    amount_received_xof: int,
    fee_xof: int,
    total_xof: int,
) -> None:
    """I2 : le vendeur a bien payé le total envoyé à MoneyFusion (montant dû + frais), mais
    MoneyFusion retient quand même des frais sur ce qu'il reverse au marchand — Access Digital
    Groupe reçoit moins que le montant dû. Le paiement est activé malgré tout (l'argent du
    vendeur a couvert ce qui lui a été demandé) ; chaque admin actif est prévenu d'ajuster
    ``MONEYFUSION_FEE_BASIS_POINTS``. Un échec d'envoi est seulement journalisé (jamais
    bloquant : l'activation est déjà décidée)."""
    from django.contrib.auth import get_user_model

    admins = get_user_model().objects.filter(role="admin", is_active=True).exclude(email="")
    for admin in admins:
        sent = send_action_email(
            to=admin.email,
            subject="Taux de frais MoneyFusion à ajuster",
            greeting="Bonjour,",
            intro=(
                f"Pour {seller.full_name}, Access Digital Groupe a reçu {amount_received_xof} "
                f"F CFA au lieu du montant dû ({amount_due_xof} F CFA), malgré le total envoyé "
                f"à MoneyFusion ({total_xof} F CFA, frais retenus par MoneyFusion : {fee_xof} "
                "F CFA). Le taux de frais MoneyFusion réglé semble trop bas, augmentez "
                "MONEYFUSION_FEE_BASIS_POINTS."
            ),
            action_label="Ouvrir la fiche du vendeur",
            link=f"{settings.FRONTEND_URL}/admin/vendeurs/{seller.public_id}",
            outro="Le paiement a déjà été activé ; seul le réglage des frais est à ajuster.",
        )
        if not sent:
            record(
                None,
                "subscription.fee_rate_alert_failed",
                seller,
                after={"to": "admin", "admin_id": admin.pk},
            )


def handle_moneyfusion_webhook(payload: dict) -> str:
    """Avis MoneyFusion (DEC-169) : non signé (aucune signature documentée), un simple signal.
    N'agit que si `tokenPay` correspond à un paiement MoneyFusion encore en attente ; l'état est
    alors relu chez MoneyFusion (source de vérité) avant toute activation ou clôture — le
    contenu de l'avis lui-même (statut, montant) n'est jamais utilisé pour décider."""
    token = str(payload.get("tokenPay") or "")
    event_type = str(payload.get("event") or "")
    valid_events = {
        "payin.session.pending",
        "payin.session.completed",
        "payin.session.cancelled",
    }
    if not token or event_type not in valid_events:
        return "ignored"
    event_id = f"{token}:{event_type}"
    try:
        with transaction.atomic():
            event = ProviderEvent.objects.create(
                provider=MONEYFUSION, event_id=event_id, event_type=event_type, payload=payload
            )
    except IntegrityError:
        return "duplicate"  # avis rejoué : aucun effet
    exists = SubscriptionPayment.objects.filter(
        provider=MONEYFUSION, provider_reference=token, status=SubscriptionPayment.Status.PENDING
    ).exists()
    outcome = _reconcile_moneyfusion_reference(token) if exists else "unknown"
    event.processed_at = timezone.now()
    event.save(update_fields=["processed_at"])
    return outcome


def reconcile_moneyfusion(seller: SellerProfile | None = None) -> list[str]:
    """Relit chez MoneyFusion chaque paiement en attente récent (d'un vendeur, ou de tous)."""
    since = timezone.now() - timedelta(days=MONEYFUSION_RECONCILE_WINDOW_DAYS)
    pending = SubscriptionPayment.objects.filter(
        provider=MONEYFUSION, status=SubscriptionPayment.Status.PENDING, created_at__gte=since
    )
    if seller is not None:
        pending = pending.filter(subscription__seller=seller)
    references = pending.order_by("created_at").values_list("provider_reference", flat=True)[:50]
    return [_reconcile_moneyfusion_reference(reference) for reference in references]


def _reconcile_moneyfusion_reference(reference: str) -> str:
    """Relit l'état d'un paiement MoneyFusion précis chez MoneyFusion et agit en conséquence :
    `paid` et montant identique active ; tout le reste (`pending`, `failure`, `no paid`, ou une
    réponse à la forme inattendue) ne change rien."""
    try:
        state = moneyfusion.payment_status(reference)
    except moneyfusion.MoneyfusionUnavailableError:
        return "unreachable"
    status = state["status"]
    if status == "paid":
        # I2 : si le marchand reçoit quand même moins que le montant dû (branche
        # ``total envoyé`` ci-dessous), ``matches`` renseigne ces détails pour que l'admin soit
        # prévenu après l'activation — jamais à l'intérieur de la transaction (un échec d'envoi
        # ne doit jamais remettre en cause l'activation déjà décidée).
        underpaid: dict = {}

        def matches(payment):  # anti-fraude : montant recontrôlé, jamais celui de l'avis
            # DEC-178 : le total (montant dû + frais) est maintenant envoyé à MoneyFusion, qui
            # doit donc reverser au moins le montant dû (`Montant` ≥ montant dû). Si
            # MoneyFusion retient malgré tout des frais sur ce qu'il reverse, le total qu'il a
            # reçu doit correspondre (`Montant` + `frais` == total envoyé).
            amount, fees = state["amount"], state.get("fees")
            if amount is None:
                return False
            if amount >= payment.amount_xof:
                return True
            if payment.total_xof is not None and fees is not None and fees >= 0:
                if amount + fees != payment.total_xof:
                    return False
                # I2 : le vendeur a bien réglé le total envoyé (montant dû + frais), mais
                # MoneyFusion retient quand même des frais sur ce qu'il reverse au marchand —
                # Access Digital Groupe reçoit moins que le montant dû. Accepté (l'argent du
                # vendeur a couvert ce qui lui a été demandé) ; le taux réglé
                # (MONEYFUSION_FEE_BASIS_POINTS) est probablement trop bas pour ce moyen de
                # paiement, journalisé et signalé à l'admin pour qu'il l'ajuste.
                underpaid.update(
                    seller=payment.subscription.seller,
                    amount_due_xof=payment.amount_xof,
                    amount_received_xof=amount,
                    fee_xof=fees,
                    total_xof=payment.total_xof,
                )
                record(
                    None,
                    "subscription.moneyfusion_fee_rate_too_low",
                    payment.subscription.seller,
                    after={
                        "amount_due_xof": payment.amount_xof,
                        "amount_received_xof": amount,
                        "fee_xof": fees,
                        "total_xof": payment.total_xof,
                    },
                )
                return True
            # Comportement d'avant DEC-178 (paiement MoneyFusion créé avant ce changement, sans
            # total enregistré) : le prix seul était envoyé, les frais étaient retenus dessus.
            return fees is not None and fees >= 0 and amount + fees == payment.amount_xof

        outcome = _activate(reference, provider=MONEYFUSION, method=state["method"], check=matches)
        if underpaid and outcome == "activated":
            _notify_fee_rate_too_low(**underpaid)
        return outcome
    # Aucune clôture automatique : la documentation ne dit pas si `failure` ou `no paid`
    # (« pas encore payé » ?) sont définitifs. Leçon SasPay (12/12/2026) : clôturer un paiement
    # que le client peut encore régler prend l'argent sans rien activer. Rester « en attente »
    # ne coûte que de l'affichage ; à revoir après un vrai essai d'échec puis de nouvel essai.
    return "pending"  # pending, failure, no paid, ou forme inattendue : ni clôturé ni activé


def _activate(reference: str, *, provider: str, method: str, check=None) -> str:
    # I1 (relecture 2/3) : si l'activation est abandonnée alors que l'argent est pris
    # (``quote_stale``/``upgrade_too_late``), des e-mails partent après la transaction
    # (jamais depuis l'intérieur : un échec d'envoi ne doit jamais annuler ce qui a déjà été
    # décidé). ``needs_review`` porte le vendeur, le paiement et la raison à notifier.
    needs_review: tuple | None = None
    with transaction.atomic():
        payment = (
            SubscriptionPayment.objects.select_for_update()
            .select_related("subscription__plan", "subscription__seller")
            .filter(provider=provider, provider_reference=reference)
            .first()
        )
        if payment is None:
            return "unknown"
        if payment.status != SubscriptionPayment.Status.PENDING:
            return "already_processed"
        if check is not None and not check(payment):
            return "amount_mismatch"
        subscription = payment.subscription
        seller = SellerProfile.objects.select_for_update().get(pk=subscription.seller_id)
        now = timezone.now()
        plan = subscription.plan
        is_legacy_upgrade = subscription.ends_at is not None  # H-16 : fixée au départ (DEC-130)
        outcome = "activated"
        if is_legacy_upgrade:
            if subscription.ends_at <= now:
                # Payé après l'échéance visée : rien n'est activé, l'admin tranche (journal).
                payment.status = SubscriptionPayment.Status.SUCCEEDED
                payment.paid_at = now
                payment.save(update_fields=["status", "paid_at", "updated_at"])
                subscription.status = Subscription.Status.CANCELLED
                subscription.save(update_fields=["status", "updated_at"])
                record(
                    None,
                    "subscription.upgrade_paid_too_late",
                    seller,
                    after={"level": subscription.plan_id, "amount_xof": payment.amount_xof},
                )
                outcome = "upgrade_too_late"
                needs_review = (
                    seller,
                    payment,
                    subscription,
                    "le paiement est arrivé après l'échéance de la montée visée",
                )
            else:
                Subscription.objects.filter(
                    seller=seller, status=Subscription.Status.ACTIVE
                ).update(status=Subscription.Status.EXPIRED)
                subscription.starts_at = now
                subscription.status = Subscription.Status.ACTIVE
                subscription.save(update_fields=["starts_at", "status", "updated_at"])
        else:
            # DEC-168 : règle unique, celle que l'admin applique aussi.
            period = plan_period(seller, plan, now)
            if _quote_is_stale(subscription, seller, now):
                # B1, adapté à DEC-168 : le niveau de départ annoncé au devis n'est plus le
                # niveau actuel — l'état a changé depuis (ex. une autre montée ou descente
                # confirmée pendant que ce lien de paiement attendait). On n'active rien à sa
                # place : l'argent est pris, la demande annulée, l'admin est prévenu (même
                # schéma que `upgrade_too_late`).
                payment.status = SubscriptionPayment.Status.SUCCEEDED
                payment.paid_at = now
                payment.save(update_fields=["status", "paid_at", "updated_at"])
                subscription.status = Subscription.Status.CANCELLED
                subscription.save(update_fields=["status", "updated_at"])
                record(
                    None,
                    "subscription.quote_stale_cancelled",
                    seller,
                    after={
                        "quoted_kind": subscription.quoted_kind,
                        "quoted_current_level": subscription.quoted_current_level,
                        "level": subscription.plan_id,
                        "amount_xof": payment.amount_xof,
                    },
                )
                outcome = "quote_stale"
                needs_review = (
                    seller,
                    payment,
                    subscription,
                    "le niveau du vendeur a changé entre le devis et la confirmation de ce "
                    "paiement",
                )
            else:
                apply_period(
                    seller,
                    plan,
                    period,
                    price_xof=payment.amount_xof,
                    now=now,
                    subscription=subscription,
                )
        if needs_review is None:
            payment.status = SubscriptionPayment.Status.SUCCEEDED
            payment.paid_at = now
            payment.save(update_fields=["status", "paid_at", "updated_at"])
            record(
                None,
                "subscription.paid_online",
                seller,
                after={
                    "level": subscription.plan_id,
                    "starts_at": subscription.starts_at.isoformat(),
                    "ends_at": subscription.ends_at.isoformat(),
                    "amount_xof": payment.amount_xof,
                    "provider": provider,
                    "method": method,
                },
            )
            schedule_welcome_email(subscription)  # DEC-157 : premier abonnement seulement
    if needs_review is not None:
        _notify_payment_needs_manual_review(*needs_review)
        return outcome
    return "activated"


def _close(reference: str, *, failed: bool, provider: str = BICTORYS) -> bool:
    # Mise à jour conditionnelle atomique (``UPDATE ... WHERE status = pending``) : si
    # ``_activate`` a déjà réussi entre-temps (webhook, relecture ou synchronisation
    # concurrents), la condition ne tient plus à l'exécution et aucune ligne n'est touchée
    # — un paiement déjà réussi n'est jamais reclôturé en échec.
    with transaction.atomic():
        updated = SubscriptionPayment.objects.filter(
            provider=provider,
            provider_reference=reference,
            status=SubscriptionPayment.Status.PENDING,
        ).update(status=SubscriptionPayment.Status.FAILED, updated_at=timezone.now())
        if not updated:
            return False
        subscription_id = SubscriptionPayment.objects.get(
            provider=provider, provider_reference=reference
        ).subscription_id
        Subscription.objects.filter(pk=subscription_id).update(status=Subscription.Status.CANCELLED)
    return True
