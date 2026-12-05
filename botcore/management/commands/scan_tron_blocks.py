import time

from django.core.management.base import BaseCommand, CommandError

from botcore.services.tron import TronConfigurationError, configure_tron_provider, scan_blocks


class Command(BaseCommand):
    help = "Scan confirmed TRON blocks and store read-only transfer events."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--confirmations", type=int, default=20)
        parser.add_argument("--batch-size", type=int, default=20)

    def handle(self, *args, **options):
        try:
            provider, settings = configure_tron_provider()
        except TronConfigurationError as exc:
            raise CommandError(str(exc)) from None
        while True:
            result = scan_blocks(provider, confirmations=options["confirmations"], batch_size=options["batch_size"])
            self.stdout.write(str(result))
            if options["once"]:
                return
            time.sleep(settings.tron_poll_interval or 30)
