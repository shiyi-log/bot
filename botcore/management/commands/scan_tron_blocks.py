import time

from django.core.management.base import BaseCommand, CommandError

from botcore.runtime_logging import elapsed_ms, format_runtime_event, runtime_error_fields, write_runtime_event
from botcore.tron.providers import TronConfigurationError, configure_tron_provider
from botcore.tron.scanner import scan_blocks


LOG_COMPONENT = "botcore.tron"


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
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "tron.scan_configuration_failed", str(exc),
            )) from None

        interval = settings.tron_poll_interval or 30
        write_runtime_event(
            self.stdout, LOG_COMPONENT, "INFO", "tron.scan_started", "TRON 扫块已启动。",
            interval_s=interval, confirmations=options["confirmations"], batch_size=options["batch_size"],
        )
        try:
            while True:
                started = time.monotonic()
                try:
                    result = scan_blocks(
                        provider, confirmations=options["confirmations"], batch_size=options["batch_size"],
                    )
                except Exception as exc:
                    raise CommandError(format_runtime_event(
                        LOG_COMPONENT, "ERROR", "tron.scan_failed", "TRON 扫块失败。",
                        duration_ms=elapsed_ms(started), **runtime_error_fields(exc),
                    )) from None
                if result["scanned"] or options["verbosity"] >= 2 or options["once"]:
                    write_runtime_event(
                        self.stdout, LOG_COMPONENT, "INFO" if result["scanned"] or options["once"] else "DEBUG",
                        "tron.scan_finished", "TRON 扫块完成。", duration_ms=elapsed_ms(started), **result,
                    )
                if options["once"]:
                    return
                time.sleep(interval)
        finally:
            write_runtime_event(self.stdout, LOG_COMPONENT, "INFO", "tron.scan_stopped", "TRON 扫块已停止。")
