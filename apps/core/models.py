"""Modèles abstraits partagés (docs/database/database-design.md §1)."""

import uuid

from django.db import models


class TimeStampedModel(models.Model):
    """Horodatages de création et de modification, en UTC (principe 7)."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class PublicIdModel(models.Model):
    """Identifiant public non devinable, seul exposé par l'API (principe 1, protection IDOR)."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        abstract = True


class AppendOnlyError(Exception):
    """Levée quand on tente de modifier ou de supprimer une ligne d'un journal."""


class AppendOnlyModel(models.Model):
    """Journal en ajout seul : argent, stock, statuts, audit (principe 4, BR-PAY-10).

    Une correction se fait par une nouvelle écriture, jamais en modifiant l'ancienne.
    La protection couvre save() et delete() sur une instance. Les mises à jour de masse
    (QuerySet.update) sont interdites par convention et par la revue de code.
    """

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError(f"{type(self).__name__} est un journal : modification interdite.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError(f"{type(self).__name__} est un journal : suppression interdite.")
