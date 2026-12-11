from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from botcore.tron.notification_retention import prune_tron_notifications
from botcore.tron.redis_store import TronRedisUnavailable, get_tron_store


class Command(BaseCommand):
    help = "清理 TRON Redis 中已结束的通知和已过期的机器人退避。"

    def add_arguments(self, parser) -> None:
        parser.add_argument("--days", type=int, default=30, help="已结束通知的保留天数，默认为 30。")

    def handle(self, *args, days: int, **options) -> None:
        if days < 1:
            raise CommandError("--days 必须为正整数。")
        now = timezone.now()
        try:
            finished_before = now - timedelta(days=days)
        except OverflowError:
            raise CommandError("--days 超出支持范围。") from None
        try:
            notifications, backoffs = prune_tron_notifications(
                get_tron_store(), finished_before=finished_before, now=now,
            )
        except TronRedisUnavailable as error:
            raise CommandError(str(error)) from None
        self.stdout.write(f"已清理 {notifications} 条已结束通知和 {backoffs} 条过期机器人退避。")
