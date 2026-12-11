from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from botcore.tron.redis_import import import_legacy_tron_records
from botcore.tron.redis_store import TronRedisUnavailable, get_tron_store


class Command(BaseCommand):
    help = "从旧数据库初始化 TRON Redis 持久存储。导入前请停止旧版扫块、监控和通知进程。"

    def handle(self, *args, **options):
        try:
            counts = import_legacy_tron_records(get_tron_store(require_initialized=False))
        except TronRedisUnavailable as error:
            raise CommandError(str(error)) from None
        except DatabaseError:
            raise CommandError("读取旧版 TRON 数据失败。") from None
        if counts is None:
            self.stdout.write("TRON Redis 持久存储已初始化。")
        else:
            self.stdout.write(
                f'已初始化 TRON Redis，导入 {counts["cursor"]} 个游标、'
                f'{counts["events"]} 条转账、{counts["alerts"]} 条提醒、'
                f'{counts["notifications"]} 条通知和 {counts["permissions"]} 条权限记录。'
            )
