"""为直接访问本机调试控制台的请求提供独立的审计身份。"""

import os
from ipaddress import ip_address

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import MiddlewareNotUsed
from django.db import DatabaseError, connection
from django.http import JsonResponse

from botcore.api.operator_access import is_local_backoffice_request, is_local_launcher_request, is_named_staff_admin
from botcore.services.staff import DEBUG_OPERATOR_MARKER, DEBUG_OPERATOR_NAME, is_debug_operator


def _local_database():
    if connection.vendor == "sqlite":
        return True
    host = connection.settings_dict["HOST"]
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


class DebugAdminMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        if (
            not settings.DEBUG or not settings.BOT_LOCAL_SUPPORT_SETTINGS or settings.BOT_BACKOFFICE_REQUIRE_AUTH
            or settings.DJANGO_ENV == "production" or os.getenv("BOT_DEPLOY_ROOT") or not _local_database()
        ):
            raise MiddlewareNotUsed
        # 启动时绑定一次主键。同名账号、停用或撤权都不能触发覆盖、提权或借用。
        actor, _ = get_user_model().objects.get_or_create(
            username=DEBUG_OPERATOR_NAME,
            defaults={
                "first_name": "本机调试超级管理员", "password": DEBUG_OPERATOR_MARKER,
                "is_staff": True, "is_superuser": True, "is_active": True,
            },
        )
        self.actor_id = actor.pk if is_debug_operator(actor) and is_named_staff_admin(actor) else None

    def __call__(self, request):
        # 登录、退出始终交给 Django 原本的会话流程。
        if request.path_info in {"/api/backoffice/session/", "/api/private-support/session/"} and request.method != "GET":
            return self.get_response(request)
        if (
            self.actor_id and request.path_info.startswith("/api/")
            and settings.SESSION_COOKIE_NAME not in request.COOKIES
            and is_local_launcher_request(request) and is_local_backoffice_request(request)
        ):
            try:
                actor = get_user_model().objects.get(pk=self.actor_id)
            except (get_user_model().DoesNotExist, DatabaseError):
                return JsonResponse({"detail": "调试身份不可用，请核对本机开发库。"}, status=503)
            if not is_debug_operator(actor) or not is_named_staff_admin(actor):
                return JsonResponse({"detail": "调试身份已变更，请重新启动本机调试。"}, status=403)
            # 只替换当前请求的用户，不调用 login，不写入可带离回环地址的会话。
            request.user = actor
            request._bot_debug_actor_id = actor.pk
        return self.get_response(request)
