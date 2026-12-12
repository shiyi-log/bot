import os
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connection

from botcore.runtime_logging import (
    RuntimeWarningLimiter,
    elapsed_ms,
    format_runtime_event,
    runtime_error_fields,
    write_runtime_event,
)
from botcore.tron.monitoring import poll_enabled_addresses
from botcore.tron.providers import (
    TronConfigurationError, TronGridProvider, TronMonitoringPaused, configure_tron_provider,
)
from botcore.tron.redis_store import TronRedisUnavailable


LOG_COMPONENT = "botcore.tron"


def _interval(seconds: int) -> int:
    try:
        return seconds or max(5, int(os.getenv("TRON_POLL_INTERVAL", "30")))
    except ValueError:
        raise CommandError(format_runtime_event(
            LOG_COMPONENT, "ERROR", "tron.monitor_configuration_failed", "TRON_POLL_INTERVAL 必须为整数。",
        )) from None


class Command(BaseCommand):
    help = "Poll configured TRON addresses using read-only TRONGrid endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Poll once and exit.")

    def handle(self, *args, once: bool, verbosity: int, **options) -> None:
        warnings = RuntimeWarningLimiter()
        provider = None
        try:
            while True:
                if not once and not connection.in_atomic_block:
                    close_old_connections()
                try:
                    configured, settings = configure_tron_provider(require_monitoring=True, previous=provider)
                except TronMonitoringPaused as exc:
                    if once:
                        raise
                    interval = _interval(exc.interval)
                    if warnings.permits("monitor_configuration", str(exc)):
                        write_runtime_event(
                            self.stderr, LOG_COMPONENT, "WARNING", "tron.monitor_configuration_waiting",
                            "TRON 地址监控未启用或缺少密钥，等待配置。", retry_in_s=interval,
                        )
                else:
                    interval = _interval(settings.tron_poll_interval)
                    if provider is None:
                        write_runtime_event(
                            self.stdout, LOG_COMPONENT, "INFO", "tron.monitor_started",
                            "TRON 地址监控已启动。", interval_s=interval,
                        )
                    provider = configured
                    self._poll(provider, interval, warnings, once=once, verbosity=verbosity)
                    if once:
                        return
                time.sleep(interval)
        except KeyboardInterrupt:
            return
        except TronConfigurationError as exc:
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "tron.monitor_configuration_failed", str(exc),
            )) from None
        finally:
            if provider is not None:
                write_runtime_event(self.stdout, LOG_COMPONENT, "INFO", "tron.monitor_stopped", "TRON 地址监控已停止。")

    def _poll(
        self, provider: TronGridProvider, interval: int, warnings: RuntimeWarningLimiter, *, once: bool, verbosity: int,
    ) -> None:
        started = time.monotonic()
        try:
            result = poll_enabled_addresses(provider)
        except TronRedisUnavailable as exc:
            message = exc.diagnostic.value if exc.diagnostic else "TRON Redis 持久存储暂时不可用。"
            if once:
                raise CommandError(format_runtime_event(
                    LOG_COMPONENT, "ERROR", "tron.monitor_redis_failed", message, duration_ms=elapsed_ms(started),
                )) from None
            if warnings.permits("monitor_redis", message):
                write_runtime_event(
                    self.stderr, LOG_COMPONENT, "WARNING", "tron.monitor_redis_failed", message,
                    retry_in_s=interval, duration_ms=elapsed_ms(started),
                )
            return
        except Exception as exc:
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "tron.monitor_failed", "TRON 地址监控失败。",
                duration_ms=elapsed_ms(started), **runtime_error_fields(exc),
            )) from None
        duration_ms = elapsed_ms(started)
        if result["updated"] or verbosity >= 2 or once:
            write_runtime_event(
                self.stdout, LOG_COMPONENT, "INFO" if result["updated"] or once else "DEBUG",
                "tron.monitor_finished", "TRON 地址检查完成。", duration_ms=duration_ms, **result,
            )
        if result["errors"]:
            if once:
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
