"""Calculs de délais (DEC-174 : 7 jours sur 7, 24 h sur 24, sans jours fériés).

Remplace l'ancien calcul en heures ouvrées (DEC-63, du lundi au vendredi), abandonné :
les délais de la plateforme (versement de la commission, réponse à une contestation…) sont
désormais de simples durées calendaires. Le Sénégal est en UTC+0 toute l'année : le calcul
en UTC suffit.
"""

import calendar
from datetime import datetime, timedelta


def add_hours(start: datetime, hours: int) -> datetime:
    """Ajoute `hours` heures calendaires (DEC-174) : week-ends et jours fériés comptent."""
    return start + timedelta(hours=hours)


def add_months(moment: datetime, months: int) -> datetime:
    """Même jour du mois, quelques mois plus tard (borné au dernier jour du mois)."""
    month_index = moment.month - 1 + months
    year, month = moment.year + month_index // 12, month_index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)
