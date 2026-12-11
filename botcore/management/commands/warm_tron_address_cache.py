from django.core.management.base import BaseCommand, CommandError

from botcore.runtime_logging import format_runtime_event, write_runtime_event
from botcore.tron.address_cache import ADDRESS_CACHE_ERRORS, warm_monitored_addresses


class Command(BaseCommand):
    help = "将已启用的 TRON 监控地址写入 Redis。"

    def handle(self, *args, **options):
        try:
            count = warm_monitored_addresses()
        except ADDRESS_CACHE_ERRORS as error:
            raise CommandError(format_runtime_event(
                "botcore.tron", "WARNING", "tron.address_cache_warmup_failed",
                "TRON 监控地址缓存预热失败。", error_type=type(error).__name__,
            )) from None
        if count is not None:
            write_runtime_event(
                self.stdout, "botcore.tron", "INFO", "tron.address_cache_ready",
                "TRON 监控地址已写入 Redis。", addresses=count,
            )
