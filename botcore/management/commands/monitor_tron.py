import os
import time

from django.core.management.base import BaseCommand, CommandError

from botcore.runtime_logging import (
    RuntimeWarningLimiter,
    elapsed_ms,
    format_runtime_event,
    runtime_error_fields,
    write_runtime_event,
)
from botcore.tron.monitoring import poll_enabled_addresses
from botcore.tron.providers import TronConfigurationError, configure_tron_provider


LOG_COMPONENT = "botcore.tron"


class Command(BaseCommand):
    help = "Poll configured TRON addresses using read-only TRONGrid endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Poll once and exit.")

    def handle(self, *args, **options):
        try:
            provider, settings = configure_tron_provider(require_monitoring=True)
        except TronConfigurationError as exc:
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "tron.monitor_configuration_failed", str(exc),
            )) from None
        try:
            interval = settings.tron_poll_interval or max(5, int(os.getenv("TRON_POLL_INTERVAL", "30")))
        except ValueError:
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "tron.monitor_configuration_failed", "TRON_POLL_INTERVAL 必须为整数。",
            )) from None

        warnings = RuntimeWarningLimiter()
        write_runtime_event(
            self.stdout, LOG_COMPONENT, "INFO", "tron.monitor_started", "TRON 地址监控已启动。", interval_s=interval,
        )
        try:
            while True:
                started = time.monotonic()
                try:
                    result = poll_enabled_addresses(provider)
                except Exception as exc:
                    raise CommandError(format_runtime_event(
                        LOG_COMPONENT, "ERROR", "tron.monitor_failed", "TRON 地址监控失败。",
                        duration_ms=elapsed_ms(started), **runtime_error_fields(exc),
                    )) from None
                duration_ms = elapsed_ms(started)
                if result["updated"] or options["verbosity"] >= 2 or options["once"]:
                    write_runtime_event(
                        self.stdout, LOG_COMPONENT, "INFO" if result["updated"] or options["once"] else "DEBUG",
                        "tron.monitor_finished", "TRON 地址检查完成。", duration_ms=duration_ms, **result,
                    )
                if result["errors"]:
                    if options["once"]:
                        write_runtime_event(
                            self.stderr, LOG_COMPONENT, "ERROR", "tron.monitor_incomplete", "部分 TRON 地址检查失败。",
                            errors=result["errors"], duration_ms=duration_ms,
                        )
                    elif warnings.permits("monitor_address_check"):
                        write_runtime_event(
                            self.stderr, LOG_COMPONENT, "WARNING", "tron.monitor_retry_scheduled",
                            "部分 TRON 地址检查失败，将在下轮检查时重试。",
                            errors=result["errors"], retry_in_s=interval, duration_ms=duration_ms,
                        )
                if options["once"]:
                    return
                try:
                    time.sleep(interval)
                except KeyboardInterrupt:
                    return
        finally:
            write_runtime_event(self.stdout, LOG_COMPONENT, "INFO", "tron.monitor_stopped", "TRON 地址监控已停止。")
