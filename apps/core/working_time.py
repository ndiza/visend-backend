"""Calculs de délais en heures ouvrées (DEC-63 : du lundi au vendredi).

Les jours fériés ne sont pas encore pris en compte : la règle n'est pas décidée (PD-10).
Le Sénégal est en UTC+0 toute l'année : le calcul en UTC suffit.
"""

import calendar
from datetime import datetime, timedelta


def _is_working_day(moment: datetime) -> bool:
    return moment.weekday() < 5  # lundi = 0 … vendredi = 4


def add_working_hours(start: datetime, hours: int) -> datetime:
    """Ajoute `hours` heures en ne comptant que les heures du lundi au vendredi."""
    moment = start
    remaining = timedelta(hours=hours)
    while remaining > timedelta(0):
        if not _is_working_day(moment):
            # Saut au lundi 00:00 suivant.
            moment = (moment + timedelta(days=7 - moment.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            continue
        end_of_day = moment.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        step = min(remaining, end_of_day - moment)
        moment += step
        remaining -= step
    return moment


def add_months(moment: datetime, months: int) -> datetime:
    """Même jour du mois, quelques mois plus tard (borné au dernier jour du mois)."""
    month_index = moment.month - 1 + months
    year, month = moment.year + month_index // 12, month_index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)
