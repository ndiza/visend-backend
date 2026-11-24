from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    name = "apps.integrations"
    verbose_name = "Intégrations des prestataires"

    def ready(self):
        from apps.integrations import checks  # noqa: F401  (enregistre les contrôles)
