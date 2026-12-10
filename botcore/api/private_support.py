"""管理机器人的私聊客服接收者及 Django 管理员会话。"""

import json
import re

from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.forms import AuthenticationForm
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


_CHAT_ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")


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


def _session_status(request: HttpRequest) -> JsonResponse:
    user = request.user
    return JsonResponse({
        "authenticated": user.is_authenticated and user.is_active and user.is_superuser,
        "csrf_token": get_token(request),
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


def _parse_chat_ids(request: HttpRequest) -> list[str] | None:
    payload = _json_object(request)
    if payload is None or payload.keys() != {"admin_chat_ids"}:
        return None
    values = payload["admin_chat_ids"]
    if not isinstance(values, list):
        return None
    chat_ids = []
    for value in values:
        if (
            not isinstance(value, str) or _CHAT_ID_PATTERN.fullmatch(value) is None
            or not is_valid_update_id(int(value))
        ):
            return None
        chat_ids.append(value)
    return list(dict.fromkeys(chat_ids))


@sensitive_variables("token")
def _current_token_identity(bot: TelegramBot) -> int:
    token = bot.resolve_token()
    if not re.fullmatch(r"[0-9]{1,19}:[A-Za-z0-9_-]+", token):
        return 0
    return TelegramBotAPITransport(token).telegram_bot_id


@transaction.atomic
def _save_admin_chat_ids(bot_id: int, user_id: int, chat_ids: list[str]) -> JsonResponse:
    bots = TelegramBot.objects.filter(pk=bot_id)
    if connection.vendor == "sqlite":
        # SQLite 忽略行锁。先取得写锁，再读取管理员权限和机器人令牌。
        bots.update(updated_at=F("updated_at"))
    if not get_user_model().objects.select_for_update().filter(pk=user_id, is_active=True, is_superuser=True).exists():
        return _detail("请使用 Django 超级管理员账号登录客服管理。", 403)
    bot = bots.select_for_update().first()
    if bot is None:
        return _detail("机器人不存在。", 404)
    if not chat_ids:
        BotSupportSettings.objects.filter(bot=bot).delete()
        return JsonResponse({"admin_chat_ids": []})

    telegram_bot_id = _current_token_identity(bot)
    if not is_valid_update_id(telegram_bot_id):
        return _detail("请先为机器人配置有效的 Telegram 令牌。", 400)
    BotSupportSettings.objects.update_or_create(
        bot=bot, defaults={"telegram_bot_id": telegram_bot_id, "admin_chat_ids": chat_ids},
    )
    return JsonResponse({"admin_chat_ids": chat_ids})


@never_cache
@csrf_protect
@require_http_methods(["GET", "PUT"])
def support_settings(request: HttpRequest, bot_id: int) -> JsonResponse:
    user = request.user
    if not user.is_authenticated or not user.is_active or not user.is_superuser:
        return _detail("请使用 Django 超级管理员账号登录客服管理。", 403 if user.is_authenticated else 401)

    if request.method == "GET":
        bot = TelegramBot.objects.select_related("support_settings").filter(pk=bot_id).first()
        if bot is None:
            return _detail("机器人不存在。", 404)
        settings = getattr(bot, "support_settings", None)
        return JsonResponse({"admin_chat_ids": settings.admin_chat_ids if settings is not None else []})

    chat_ids = _parse_chat_ids(request)
    if chat_ids is None:
        return _detail("接收者必须是有效的 Telegram 正整数私聊 ID，使用字符串提交。", 400)
    return _save_admin_chat_ids(bot_id, user.pk, chat_ids)
