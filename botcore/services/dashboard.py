import json
import logging

from django.core.cache import caches
from django.db.models import Count, Q, Sum
from django.utils import timezone
from redis.exceptions import RedisError

from botcore.models import BotSettings, TelegramBot, TelegramGroup, TelegramUser, TronAddress
from botcore.tron.subscriptions import eligible_addresses

logger = logging.getLogger(__name__)
SUMMARY_KEY = "dashboard:summary"


class DashboardCacheSerializer:
    dumps = staticmethod(json.dumps)

    @staticmethod
    def loads(data):
        snapshot = json.loads(data)
        if not isinstance(snapshot, dict):
            raise ValueError("Expected a dashboard snapshot object")
        return snapshot


def _log_cache_fallback(operation: str, error: Exception) -> None:
    if caches["default"].add(f"dashboard:fallback:{operation}", True, timeout=60):
        logger.warning(
            "cache.dashboard_unavailable operation=%s error_type=%s 仪表盘通过数据库继续提供统计。",
            operation,
            type(error).__name__,
        )


def _collect_statistics() -> dict:
    tron = eligible_addresses().aggregate(
        active_tron_addresses=Count("pk"),
        total_balance_sun=Sum("balance_sun", default=0),
        tron_errors=Count("pk", filter=Q(status=TronAddress.Status.ERROR)),
    )
    return {
        "telegram_users": TelegramUser.objects.count(),
        "telegram_groups": TelegramGroup.objects.count(),
        **tron,
        "generated_at": timezone.now().isoformat().replace("+00:00", "Z"),
    }


def _dashboard_statistics() -> dict:
    cache = caches["dashboard"]
    try:
        statistics = cache.get(SUMMARY_KEY)
    except (RedisError, ValueError, TypeError) as error:
        _log_cache_fallback("read", error)
        return _collect_statistics()
    if statistics is not None:
        return statistics

    statistics = _collect_statistics()
    try:
        cache.set(SUMMARY_KEY, statistics)
    except RedisError as error:
        _log_cache_fallback("write", error)
    return statistics


def get_dashboard_summary() -> dict:
    return {
        **_dashboard_statistics(),
        "bot_enabled": TelegramBot.objects.filter(enabled=True).exists(),
        "telegram_bots": TelegramBot.objects.count(),
        "tron_monitor_enabled": BotSettings.load().tron_monitor_enabled,
    }
