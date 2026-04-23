import os
import threading
import time

from django.apps import AppConfig


class AdventuresConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'adventures'

    def ready(self):
        import adventures.signals  # Import signals when the app is ready

        # Only start the background thread in the main process (not the reloader child)
        if os.environ.get('RUN_MAIN') != 'true':
            return

        from adventures.gemspot_monitoring import gemspot_monitoring_store

        def _periodic_summarize():
            while True:
                time.sleep(60)
                try:
                    gemspot_monitoring_store.summarize(
                        current_model_version="staging-v1",
                        window_seconds=3600,
                    )
                except Exception:
                    pass

        t = threading.Thread(target=_periodic_summarize, daemon=True, name='gemspot-monitoring-summarizer')
        t.start()