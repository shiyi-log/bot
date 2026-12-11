"""从数据库重建 Redis 中的 TRON 监控地址快照。"""

import json
import logging

from django.core.cache import caches
from django.core.cache.backends.dummy import DummyCache
from django.db import DatabaseError
from redis.exceptions import RedisError

from botcore.runtime_logging import RuntimeWarningLimiter
from botcore.tron.subscriptions import eligible_addresses

MONITORED_ADDRESSES_KEY = "tron:monitored-addresses"
ADDRESS_CACHE_ERRORS = (RedisError, ValueError, TypeError, DatabaseError)

logger = logging.getLogger(__name__)
_warnings = RuntimeWarningLimiter()


class MonitoredAddressSerializer:
    dumps = staticmethod(json.dumps)
    loads = staticmethod(json.loads)


def _collect_monitored_addresses() -> list[str]:
    return list(eligible_addresses().order_by("address").values_list("address", flat=True))


def warm_monitored_addresses() -> int | None:
    """启动时发布当前完整快照，包括空名单。"""
    cache = caches["tron_addresses"]
    if isinstance(cache, DummyCache):
        return None

    addresses = _collect_monitored_addresses()
    cache.set(MONITORED_ADDRESSES_KEY, addresses)
    return len(addresses)


def refresh_monitored_addresses() -> None:
    """常驻扫块期间补齐过期快照，缓存失败时继续扫块。"""
    cache = caches["tron_addresses"]
    if isinstance(cache, DummyCache):
        return

    try:
        if not cache.has_key(MONITORED_ADDRESSES_KEY):
            cache.add(MONITORED_ADDRESSES_KEY, _collect_monitored_addresses())
    except ADDRESS_CACHE_ERRORS as error:
        if _warnings.permits("tron_address_cache_refresh"):
            logger.warning(
                "cache.tron_addresses_unavailable error_type=%s 扫块继续从数据库读取监控地址配置。",
                type(error).__name__,
            )
