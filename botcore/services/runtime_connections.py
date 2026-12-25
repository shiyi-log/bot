"""只检查当前进程的连接，避免向待重启的地址发送请求。"""

from collections.abc import Callable
from contextlib import closing

from django.conf import settings
from django.db import connection
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry


def _database_status() -> str:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            status = "connected" if cursor.fetchone() == (1,) else "disconnected"
    except Exception:
        status = "disconnected"
    return status


@sensitive_variables()
def _redis_status() -> str:
    url = settings.TRON_REDIS_URL or getattr(settings, "REDIS_URL", "")
    if not url:
        return "not_configured"
    # URL 查询参数优先于 from_url 的关键字参数。仅在新建的探测连接池内限制超时和重试。
    with closing(Redis.from_url(url)) as client:
        client.get_connection_kwargs().update(
            socket_connect_timeout=1, socket_timeout=1, retry=Retry(NoBackoff(), 0),
        )
        return "connected" if client.ping() is True else "disconnected"


def _check(probe: Callable[[], str]) -> dict[str, str]:
    try:
        status = probe()
    except Exception:
        # 驱动异常可能带有凭据。单项探测失败不影响另一项，也不改变已完成的保存结果。
        status = "disconnected"
    return {"status": status, "checked_at": timezone.now().isoformat()}


def check_runtime_connections() -> dict[str, dict[str, str]]:
    return {"database": _check(_database_status), "redis": _check(_redis_status)}
