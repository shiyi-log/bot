"""为直接访问本机调试控制台的请求提供独立的审计身份。"""

import logging
import os
from ipaddress import ip_address
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import MiddlewareNotUsed
from django.db import Error as DjangoDatabaseError, connection
from django.http import JsonResponse

from botcore.api.operator_access import is_local_launcher_request, is_named_staff_admin
from botcore.services.staff import DEBUG_OPERATOR_MARKER, DEBUG_OPERATOR_NAME, is_debug_operator


logger = logging.getLogger(__name__)


def _local_sqlite() -> bool:
    if connection.is_in_memory_db():
        # 仅允许真正的进程内存库，不能只根据文件名里的参数判断。
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA database_list")
            return any(name == "main" and not path for _, name, path in cursor.fetchall())
    expected = settings.BASE_DIR / "db.sqlite3"
    path = Path(connection.settings_dict["NAME"])
    if path != expected or path.resolve(strict=True) != expected or not path.is_file():
        return False
    info = path.stat()
    return (
        info.st_nlink == 1 and info.st_dev == settings.BASE_DIR.stat().st_dev
        and (not hasattr(os, "getuid") or info.st_uid == os.getuid())
    )


def _local_database() -> bool:
    try:
        if connection.vendor == "sqlite":
            return _local_sqlite()
        if connection.vendor != "mysql":
            return False
        # 回环端口也可能是共享库的转发。用当前连接核对独立开发实例和实际选中的库。
        expected = os.getenv("BOT_LOCAL_DEBUG_MYSQL_ID", "")
        host = connection.settings_dict["HOST"]
        if not expected or not (host == "localhost" or ip_address(host).is_loopback):
            return False
        with connection.cursor() as cursor:
            cursor.execute("SELECT @@server_uuid, DATABASE()")
            server, schema = cursor.fetchone()
        return bool(
            server and schema and expected == f"{server}/{schema}"
            and schema == connection.settings_dict["NAME"]
        )
    except (DjangoDatabaseError, OSError, RuntimeError, ValueError):
        return False


class DebugAdminMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        if (
            not settings.DEBUG or not settings.BOT_LOCAL_SUPPORT_SETTINGS or settings.BOT_BACKOFFICE_REQUIRE_AUTH
            or settings.DJANGO_ENV == "production" or os.getenv("BOT_DEPLOY_ROOT")
        ):
            raise MiddlewareNotUsed
        self.actor_id = None
        if not _local_database():
            return
        # 启动时绑定一次主键。同名账号、停用或撤权都不能触发覆盖、提权或借用。
        try:
            actor, _ = get_user_model().objects.get_or_create(
                username=DEBUG_OPERATOR_NAME,
                defaults={
                    "first_name": "本机调试超级管理员", "password": DEBUG_OPERATOR_MARKER,
                    "is_staff": True, "is_superuser": True, "is_active": True,
                },
            )
        except DjangoDatabaseError:
            # 本进程不再尝试绑定，保留普通登录流程。异常可能含数据库连接信息。
            logger.error("本机调试身份初始化失败，请检查开发库并重启。")
            return
        self.actor_id = actor.pk if is_debug_operator(actor) and is_named_staff_admin(actor) else None

    def __call__(self, request):
        if request.path_info.startswith("/api/") and is_local_launcher_request(request):
            # 启动和处理请求可能使用不同的数据库连接。拒绝后也不能退回受限免登录身份。
            if not self.actor_id or not _local_database():
                request._bot_local_identity_blocked = True
                return self.get_response(request)
            # 登录、退出始终交给 Django 原本的会话流程。
            if request.method != "GET" and request.path_info in {
                "/api/backoffice/session/", "/api/private-support/session/",
            }:
                return self.get_response(request)
            try:
                actor = get_user_model().objects.get(pk=self.actor_id)
            except (get_user_model().DoesNotExist, DjangoDatabaseError):
                return JsonResponse({"detail": "调试身份不可用，请核对本机开发库。"}, status=503)
            if not is_debug_operator(actor) or not is_named_staff_admin(actor):
                return JsonResponse({"detail": "调试身份已变更，请重新启动本机调试。"}, status=403)
            # 只替换当前请求的用户，不调用 login，不写入可带离回环地址的会话。
            request.user = actor
            request._bot_debug_actor_id = actor.pk
        return self.get_response(request)
