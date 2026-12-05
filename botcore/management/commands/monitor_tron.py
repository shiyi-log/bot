import os
import time

from django.core.management.base import BaseCommand, CommandError

from botcore.services.tron import TronConfigurationError, configure_tron_provider, poll_enabled_addresses


class Command(BaseCommand):
    help = "Poll configured TRON addresses using read-only TRONGrid endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Poll once and exit.")

    def handle(self, *args, **options):
        try:
            provider, settings = configure_tron_provider(require_monitoring=True)
        except TronConfigurationError as exc:
            raise CommandError(str(exc)) from None
        interval = settings.tron_poll_interval or max(5, int(os.getenv("TRON_POLL_INTERVAL", "30")))
        self.stdout.write("TRON monitoring started.")
        while True:
            result = poll_enabled_addresses(provider)
            self.stdout.write(
                f"checked={result['checked']} updated={result['updated']} errors={result['errors']}"
            )
            if options["once"]:
                return
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                self.stdout.write("TRON monitoring stopped.")
                return
