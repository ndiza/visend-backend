"""Importe les lieux de livraison depuis le modèle docs/operations/grille-transport-modele.csv.

Colonnes : ville ; zone (1 à 5 pour un quartier de Dakar, 0 hors de Dakar) ; active.
Les tarifs se règlent par zone dans l'espace admin (DEC-134, DEC-135).

Usage : python manage.py import_delivery_cities fichier.csv --admin fondateur [--dry-run]
Tout ou rien : la moindre ligne invalide annule l'import. Chaque création ou changement est
journalisé au nom de l'admin indiqué (DEC-97).
"""

import csv
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.audit.services import record
from apps.logistics.models import DeliveryCity, DeliveryZone

YES, NO = {"oui", "o", "yes", "1", "vrai"}, {"non", "n", "no", "0", "faux"}


def _bool(value: str, line: int, column: str) -> bool:
    v = (value or "").strip().lower()
    if v in YES:
        return True
    if v in NO:
        return False
    raise CommandError(f"Ligne {line} : « {column} » doit valoir oui ou non (reçu « {value} »).")


class Command(BaseCommand):
    help = "Importe la grille des villes de livraison (CSV séparé par des points-virgules)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--admin", required=True, help="Identifiant de l'admin (journal)")
        parser.add_argument("--dry-run", action="store_true", help="Vérifier sans rien écrire")

    def handle(self, *args, path, admin, dry_run, **options):
        actor = get_user_model().objects.filter(username=admin, role="admin").first()
        if actor is None:
            raise CommandError(f"Administrateur « {admin} » introuvable.")
        zones = set(DeliveryZone.objects.values_list("number", flat=True))
        rows = []
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            for line, row in enumerate(csv.DictReader(handle, delimiter=";"), start=2):
                name = (row.get("ville") or "").strip()
                if not name:
                    continue
                raw_zone = (row.get("zone") or "").strip()
                if not raw_zone.isdigit() or int(raw_zone) not in zones:
                    raise CommandError(
                        f"Ligne {line} ({name}) : zone manquante ou invalide (0 à 5)."
                    )
                active = _bool(row.get("active") or "oui", line, "active")
                rows.append((name, int(raw_zone), active))
        if not rows:
            raise CommandError("Aucune ville dans le fichier.")

        created = updated = 0
        with transaction.atomic():
            for name, zone, active in rows:
                values = {"zone_id": zone, "is_active": active}
                city = DeliveryCity.objects.filter(name__iexact=name).first()
                if city is None:
                    city = DeliveryCity.objects.create(name=name, **values)
                    record(actor, "city.created", city, after={"name": name, **values})
                    created += 1
                    continue
                before = {k: getattr(city, k) for k in values}
                if before != values:
                    for k, v in values.items():
                        setattr(city, k, v)
                    city.save()
                    record(actor, "city.updated", city, before=before, after=values)
                    updated += 1
            if dry_run:
                transaction.set_rollback(True)
        verb = "seraient" if dry_run else "ont été"
        self.stdout.write(
            f"{len(rows)} villes lues : {created} {verb} créées, {updated} modifiées."
        )
