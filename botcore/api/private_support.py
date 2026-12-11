"""管理机器人的私聊客服接收者及 Django 管理员会话。"""

import json
import re
from ipaddress import ip_address
from typing import TypeGuard
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import DisallowedHost
from django.db import connection, transaction
from django.db.models import F
from django.http import HttpRequest, JsonResponse
from django.middleware.csrf import get_token, rotate_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods

from botcore.bot.transport import TelegramBotAPITransport, is_valid_update_id
from botcore.models import BotSupportSettings, TelegramBot


_TELEGRAM_ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")
_PROXY_HEADER_PREFIXES = ("HTTP_X_FORWARDED_", "HTTP_X_ORIGINAL_FORWARDED_", "HTTP_CF_")
_PROXY_HEADERS = {
    "HTTP_FORWARDED", "HTTP_VIA", "HTTP_X_REAL_IP", "HTTP_X_CLIENT_IP", "HTTP_TRUE_CLIENT_IP",
    "HTTP_FASTLY_CLIENT_IP", "HTTP_X_CLUSTER_CLIENT_IP",
}


def _detail(message: str, status: int) -> JsonResponse:
    return JsonResponse({"detail": message}, status=status)


@sensitive_variables()
def _json_object(request: HttpRequest) -> dict[str, object] | None:
    if request.content_type != "application/json":
        return None
    try:
        payload = json.loads(request.body)
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def _local_access(request: HttpRequest) -> bool:
    """仅信任开发启动器开启的本机访问，公网代理请求仍需会话。"""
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


def _session_status(request: HttpRequest) -> JsonResponse:
    user = request.user
    return JsonResponse({
        "authenticated": user.is_authenticated and user.is_active and user.is_superuser,
        "csrf_token": get_token(request),
        "local_access": _local_access(request),
    })


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST", "DELETE"])
@sensitive_variables()
def support_session(request: HttpRequest) -> JsonResponse:
    if request.method == "GET":
        return _session_status(request)
    if request.method == "DELETE":
        logout(request)
        rotate_token(request)
        return _session_status(request)

    payload = _json_object(request)
    if payload is None or not all(isinstance(payload.get(key), str) for key in ("username", "password")):
        return _detail("请输入账号和密码。", 400)
    form = AuthenticationForm(request, data=payload)
    if not form.is_valid():
        return _detail("账号或密码无效，或账号没有客服管理权限。", 403)
    user = form.get_user()
    if not user.is_superuser:
        return _detail("账号或密码无效，或账号没有客服管理权限。", 403)
    login(request, user)
    return _session_status(request)


def _is_telegram_id(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str) and _TELEGRAM_ID_PATTERN.fullmatch(value) is not None
        and is_valid_update_id(int(value))
    )


def _parse_settings(request: HttpRequest) -> tuple[list[str], int] | None:
    payload = _json_object(request)
    if payload is None or payload.keys() != {"admin_chat_ids", "telegram_bot_id"}:
        return None
    expected_id = payload["telegram_bot_id"]
    if expected_id is not None and not _is_telegram_id(expected_id):
        return None
    values = payload["admin_chat_ids"]
    if not isinstance(values, list) or not all(_is_telegram_id(value) for value in values):
        return None
    return list(dict.fromkeys(values)), int(expected_id) if expected_id is not None else 0


@sensitive_variables("token")
def _current_token_identity(bot: TelegramBot) -> int:
    token = bot.resolve_token()
    if not re.fullmatch(r"[0-9]{1,19}:[A-Za-z0-9_-]+", token):
        return 0
    return TelegramBotAPITransport(token).telegram_bot_id


def _settings_response(telegram_bot_id: int, chat_ids: list[str]) -> JsonResponse:
    return JsonResponse({
        "telegram_bot_id": str(telegram_bot_id) if telegram_bot_id else None,
        "admin_chat_ids": chat_ids,
    })


@transaction.atomic
def _save_admin_chat_ids(
    bot_id: int, user_id: int | None, chat_ids: list[str], expected_id: int, *, local_access: bool,
) -> JsonResponse:
    bots = TelegramBot.objects.filter(pk=bot_id)
    if connection.vendor == "sqlite":
        # SQLite 忽略行锁。先取得写锁，再读取管理员权限和机器人令牌。
        bots.update(updated_at=F("updated_at"))
    if not local_access and not get_user_model().objects.select_for_update().filter(
        pk=user_id, is_active=True, is_superuser=True,
    ).exists():
        return _detail("请使用 Django 超级管理员账号登录客服管理。", 403)
    bot = bots.select_for_update().first()
    if bot is None:
        return _detail("机器人不存在。", 404)
    telegram_bot_id = _current_token_identity(bot)
    if telegram_bot_id != expected_id:
        return _detail("机器人令牌身份已变更，请重新读取客服设置。", 409)
    if not chat_ids:
        BotSupportSettings.objects.filter(bot=bot).delete()
        return _settings_response(telegram_bot_id, [])

    if not is_valid_update_id(telegram_bot_id):
        return _detail("请先为机器人配置有效的 Telegram 令牌。", 400)
    BotSupportSettings.objects.update_or_create(
        bot=bot, defaults={"telegram_bot_id": telegram_bot_id, "admin_chat_ids": chat_ids},
    )
    return _settings_response(telegram_bot_id, chat_ids)


@never_cache
@csrf_protect
@require_http_methods(["GET", "PUT"])
def support_settings(request: HttpRequest, bot_id: int) -> JsonResponse:
    user = request.user
    local_access = _local_access(request)
    if not local_access and not (user.is_authenticated and user.is_active and user.is_superuser):
        return _detail("请使用 Django 超级管理员账号登录客服管理。", 403 if user.is_authenticated else 401)

    if request.method == "GET":
        bot = TelegramBot.objects.select_related("support_settings").filter(pk=bot_id).first()
        if bot is None:
            return _detail("机器人不存在。", 404)
        telegram_bot_id = _current_token_identity(bot)
        settings = getattr(bot, "support_settings", None)
        chat_ids = []
        if telegram_bot_id and settings is not None and settings.telegram_bot_id == telegram_bot_id:
            chat_ids = settings.admin_chat_ids
        return _settings_response(telegram_bot_id, chat_ids)

    settings_data = _parse_settings(request)
    if settings_data is None:
        return _detail("请提交读取到的机器人身份和有效的 Telegram 正整数私聊 ID 列表。", 400)
    chat_ids, expected_id = settings_data
    return _save_admin_chat_ids(bot_id, user.pk, chat_ids, expected_id, local_access=local_access)
