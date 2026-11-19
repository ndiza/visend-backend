"""Découpage en périodes des graphiques (jour, semaine, mois, année). Fuseau : UTC = Dakar."""

from datetime import datetime, timedelta

from django.db.models.functions import TruncDay, TruncMonth, TruncWeek, TruncYear

# Échelle -> (troncature SQL, nombre de périodes affichées).
TIMELINE_SCALES = {
    "day": (TruncDay, 30),
    "week": (TruncWeek, 12),
    "month": (TruncMonth, 12),
    "year": (TruncYear, 5),
}


def period_starts(scale: str, count: int, now: datetime) -> list[datetime]:
    """Débuts des `count` dernières périodes, de la plus ancienne à la courante."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if scale == "day":
        return [day - timedelta(days=i) for i in range(count - 1, -1, -1)]
    if scale == "week":
        monday = day - timedelta(days=day.weekday())
        return [monday - timedelta(weeks=i) for i in range(count - 1, -1, -1)]
    if scale == "month":
        starts, cursor = [], day.replace(day=1)
        for _ in range(count):
            starts.append(cursor)
            cursor = (cursor - timedelta(days=1)).replace(day=1)
        return starts[::-1]
    year = day.replace(month=1, day=1)
    return [year.replace(year=year.year - i) for i in range(count - 1, -1, -1)]


def period_of(scale: str, moment: datetime) -> datetime:
    """Début de la période qui contient `moment` (même découpage que period_starts)."""
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    if scale == "day":
        return day
    if scale == "week":
        return day - timedelta(days=day.weekday())
    if scale == "month":
        return day.replace(day=1)
    return day.replace(month=1, day=1)
