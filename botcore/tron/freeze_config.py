"""外部预警开关与订阅生效边界。运行环境只提供连接参数，来源开关归配置库。"""

import os
from datetime import datetime
from ipaddress import ip_address
from urllib.parse import urlsplit

from botcore.models import TelegramLoginAccount, TronAlert, TronFreezeSettings
from botcore.services.bark_personal import private_accounts


PENDING = TronAlert.Type.USDT_FREEZE_PENDING
SENTINEL_WARNING = TronAlert.Type.USDT_FREEZE_SENTINEL
SENTINEL_RESULT = TronAlert.Type.USDT_FROZEN_SENTINEL
EXTERNAL_TYPES = (PENDING, SENTINEL_WARNING, SENTINEL_RESULT)


def sentinel_accounts():
    """Bark 停用时仅保留了绑定，不会启动私聊客户端。启用后私聊监听优先。"""
    accounts = TelegramLoginAccount.objects.filter(
        status=TelegramLoginAccount.Status.LOGGED_IN, telegram_id__gt=0,
    ).exclude(session_string="")
    if os.getenv("ENABLE_BARK_NETWORK") == "1":
        accounts = accounts.exclude(pk__in=private_accounts().values("pk"))
    return accounts


def pending_url() -> str:
    """仅对固定节点发起请求，不使用普通扫块器的密钥。内网节点可直接使用 HTTP。"""
    url = os.getenv("TRON_PENDING_API_URL", "").strip().rstrip("/")
    try:
        parts = urlsplit(url)
        if (
            not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or parts.port == 0 or any(c.isspace() for c in url)
        ):
            return ""
        if parts.scheme == "https":
            allowed = {
                item.strip().casefold()
                for item in os.getenv("TRON_PENDING_API_ALLOWED_HOSTS", "").split(",")
                if item.strip()
            }
            return url if parts.hostname.casefold() in allowed else ""
        if parts.scheme == "http" and (parts.hostname == "localhost" or ip_address(parts.hostname).is_private):
            return url
    except ValueError:
        pass
    return ""


def availability() -> dict[str, bool]:
    """这里只表示部署参数已设置，不推断服务是否在线。"""
    return {
        "pending_available": os.getenv("ENABLE_TRON_NETWORK") == "1" and bool(pending_url()),
        "sentinel_available": os.getenv("ENABLE_TELEGRAM_ACCOUNT_NETWORK") == "1",
        "broadcast_available": os.getenv("ENABLE_TELEGRAM_NETWORK") == "1",
    }


def source_since(config: TronFreezeSettings | None, kind: str) -> datetime | None:
    if not config:
        return None
    if kind == PENDING:
        return config.pending_since if config.pending_enabled else None
    if kind in (SENTINEL_WARNING, SENTINEL_RESULT):
        account = config.sentinel_account
        if (
            account and account.telegram_id and account.telegram_id == config.sentinel_telegram_id
            and account.status == TelegramLoginAccount.Status.LOGGED_IN
        ):
            return config.sentinel_since
    return None


def source_active(kind: str, observed_at: datetime) -> bool:
    """投递前复核数据库，关闭及重开均使旧任务失效。投递端不需要节点或个人账号网络。"""
    config = TronFreezeSettings.objects.select_related("sentinel_account").filter(pk=1).first()
    since = source_since(config, kind)
    return bool(since and since < observed_at)
