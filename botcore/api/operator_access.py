"""校验本机调试请求与 Django 操作员会话。"""

from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.http import HttpRequest


_PROXY_HEADER_PREFIXES = ("HTTP_X_FORWARDED_", "HTTP_X_ORIGINAL_FORWARDED_", "HTTP_CF_")
_PROXY_HEADERS = {
    "HTTP_FORWARDED", "HTTP_VIA", "HTTP_X_REAL_IP", "HTTP_X_CLIENT_IP", "HTTP_TRUE_CLIENT_IP",
    "HTTP_FASTLY_CLIENT_IP", "HTTP_X_CLUSTER_CLIENT_IP",
}


def is_local_launcher_request(request: HttpRequest) -> bool:
    """仅接受开发启动器启用的直接回环访问。"""
    if not settings.DEBUG or not settings.BOT_LOCAL_SUPPORT_SETTINGS:
        return False
    if any(name in _PROXY_HEADERS or name.startswith(_PROXY_HEADER_PREFIXES) for name in request.META):
        return False
    try:
        peer = ip_address(request.META.get("REMOTE_ADDR", ""))
        host = urlsplit(f"//{request.get_host()}").hostname
        return peer.is_loopback and (host in {"localhost", "localhost."} or ip_address(host).is_loopback)
    except (DisallowedHost, ValueError):
        return False


def has_superuser_session(request: HttpRequest) -> bool:
    user = request.user
    return user.is_authenticated and user.is_active and user.is_superuser
