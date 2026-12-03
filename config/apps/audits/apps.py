from django.apps import AppConfig


class AuditsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.audits"

    def ready(self):
        # Connect the signals that write the audit log.
        from .signals import connect_signals

        connect_signals()
