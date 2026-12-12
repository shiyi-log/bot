from django.core.management.base import BaseCommand, CommandError

from botcore.tron.index_repair import repair_tron_indexes
from botcore.tron.redis_store import TronRedisUnavailable, get_tron_store


class Command(BaseCommand):
    help = "核对 TRON 历史交易索引和待审核凭证，默认只预览。"

    def add_arguments(self, parser) -> None:
        parser.add_argument("--apply", action="store_true", help="停写并备份后，仅补齐缺失索引。")

    def handle(self, *args, apply: bool, **options) -> None:
        try:
            counts = repair_tron_indexes(get_tron_store(), apply=apply, report=self.stdout.write)
        except TronRedisUnavailable as error:
            raise CommandError(str(error)) from None
        action = "已补" if apply else "预览，待补"
        self.stdout.write(
            f"{action} {counts.total()} 个索引字段，event_index {counts['event_index']}，"
            f"alert_index {counts['alert_index']}，events_by_tx {counts['events_by_tx']}。"
        )
