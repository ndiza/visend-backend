"""Stockage privé des documents sensibles (DEC-75 : photo de la CNI des vendeurs)."""

import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage


class PrivateMediaStorage(FileSystemStorage):
    """Fichiers rangés sous PRIVATE_MEDIA_ROOT, jamais sous MEDIA_ROOT.

    - L'emplacement est relu dans les réglages à chaque accès (pas figé au démarrage).
    - Aucune URL publique : url() lève une erreur. La lecture passe par une vue réservée
      à l'admin, qui journalise chaque consultation (audit).
    """

    @property
    def base_location(self):
        return self._value_or_setting(self._location, settings.PRIVATE_MEDIA_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    @property
    def base_url(self):
        return None
