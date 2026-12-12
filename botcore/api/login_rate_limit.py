"""正式后台登录入口共用的跨进程限流。"""

import json
import os
import sqlite3
import stat
from contextlib import closing
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from time import time
from unicodedata import combining, normalize

from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.utils.crypto import salted_hmac


WINDOW_SECONDS = 60
ACCOUNT_LIMIT = 12
PEER_LIMIT = 30
INSTANCE_LIMIT = 120

_LOGIN_VIEWS = {
    "admin:login",
    "backoffice-session",
    "bot-deploy-session",
    "private-support-session",
}


def _login_username(request: HttpRequest) -> str:
    if request.resolver_match.view_name == "admin:login":
        username = request.POST.get("username")
    else:
        if request.content_type != "application/json":
            return ""
        try:
            payload = json.loads(request.body)
        except (ValueError, RecursionError):
            return ""
        username = payload.get("username") if isinstance(payload, dict) else None
    return username.strip()[:150] if isinstance(username, str) else ""


def _bucket_key(scope: str, value: str) -> str:
    return salted_hmac(
        f"bot-login-rate-limit:{scope}",
        value.encode("utf-8", errors="surrogatepass"),
        algorithm="sha256",
    ).hexdigest()


def _peer(request: HttpRequest) -> str:
    try:
        address = ip_address(request.META.get("REMOTE_ADDR", ""))
    except ValueError:
        return ""
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(address)


def _check_private_file(path: Path) -> None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError("限流数据库必须是由服务进程独占读写的普通文件。")
    finally:
        os.close(fd)


def _reserve_attempt(path: Path, limits: dict[str, int]) -> int:
    """一次事务扣除全部额度，超限时返回窗口剩余秒数。"""
    _check_private_file(path)
    with closing(sqlite3.connect(path, timeout=1, isolation_level=None)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time())
        window = now // WINDOW_SECONDS
        db.execute(
            "CREATE TABLE IF NOT EXISTS login_counts "
            "(key TEXT PRIMARY KEY, window INTEGER NOT NULL, count INTEGER NOT NULL)"
        )
        # 只保留当前窗口，由实例总额度限制每个窗口的键数。
        db.execute("DELETE FROM login_counts WHERE window != ?", (window,))
        counts = db.execute(
            "SELECT key, count FROM login_counts WHERE key IN (?, ?, ?)", tuple(limits),
        )
        if any(count >= limits[key] for key, count in counts):
            return WINDOW_SECONDS - now % WINDOW_SECONDS
        db.executemany(
            "INSERT INTO login_counts (key, window, count) VALUES (?, ?, 1) "
            "ON CONFLICT (key) DO UPDATE SET count = count + 1",
            ((key, window) for key in limits),
        )
    return 0


class LoginRateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, _view, _args, _kwargs):
        if (
            request.method != "POST"
            or not settings.BOT_BACKOFFICE_REQUIRE_AUTH
            or request.resolver_match.view_name not in _LOGIN_VIEWS
        ):
            return None
        username = _login_username(request)
        if not username:
            return None
        # 合并常见大小写和重音别名。来源使用直接连接的对端地址。
        canonical = "".join(char for char in normalize("NFKD", username).casefold() if not combining(char))
        limits = {
            "instance": INSTANCE_LIMIT,
            _bucket_key("account", canonical): ACCOUNT_LIMIT,
            _bucket_key("peer", _peer(request)): PEER_LIMIT,
        }
        try:
            retry_after = _reserve_attempt(Path(settings.BOT_LOGIN_RATE_LIMIT_PATH), limits)
        except (OSError, sqlite3.Error):
            return JsonResponse(
                {"detail": "登录暂时不可用，请稍后重试。"},
                status=503,
                headers={"Cache-Control": "no-store"},
            )
        if retry_after:
            return JsonResponse(
                {"detail": "登录尝试过于频繁，请稍后重试。"},
                status=429,
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )
        return None
