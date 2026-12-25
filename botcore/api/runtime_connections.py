"""保护启动阶段使用的数据库连接设置。"""

import json
import re

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.http import HttpRequest, JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods

from botcore.api.operator_access import has_superuser_session, is_local_backoffice_request, is_local_launcher_request
from botcore.services.runtime_connections import check_runtime_connections
from config.runtime_connections import (
    RuntimeConnectionConflict,
    RuntimeConnectionReadOnly,
    RuntimeConnectionStorageError,
    RuntimeConnectionValidationError,
)


_MAX_REQUEST_BYTES = 16_384


def _error(message: str, code: str, status: int, **extra) -> JsonResponse:
    return JsonResponse({"detail": message, "code": code, **extra}, status=status)


def _connection_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # 重复项不能静默采用最后一个值，尤其是清除连接和版本条件。
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


@sensitive_variables()
def _parse_changes(request: HttpRequest) -> dict[str, object] | None:
    if request.content_type != "application/json":
        return None
    try:
        body = request.body
        if len(body) > _MAX_REQUEST_BYTES:
            return None
        payload = json.loads(body, object_pairs_hook=_connection_object)
    except (RequestDataTooBig, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or not payload:
        return None
    # 只允许空串明确清除覆盖。全空白输入不能被旧 URI 的 trim 转换成清除操作。
    for key in ("database_url", "tron_redis_url"):
        value = payload.get(key)
        if isinstance(value, str) and value and not value.strip():
            return None
    return payload


@never_cache
@csrf_protect
@require_http_methods(["GET", "PATCH"])
@sensitive_variables()
def runtime_connections(request: HttpRequest) -> JsonResponse:
    connections = settings.RUNTIME_CONNECTIONS
    if not connections.enabled and not (request.method == "GET" and request.GET.get("include_managed") == "1"):
        return _error("当前部署通过启动环境配置数据库连接。", "runtime_connections_unavailable", 403)
    if not (has_superuser_session(request) or (is_local_launcher_request(request) and is_local_backoffice_request(request))):
        return _error("请使用 Django 超级管理员账号打开连接设置。", "runtime_connections_forbidden", 403)

    try:
        if request.method == "GET":
            status = connections.status(include_options=True)
            if not connections.enabled:
                status["managed"] = True
        else:
            changes = _parse_changes(request)
            if changes is None:
                return _error("请提交需要保存的连接设置。", "invalid_runtime_connections", 400)
            request._restore_connections = "restore_startup" in changes
            expected = None
            if "expected_revision" in changes:
                expected = changes.pop("expected_revision")
                if not changes or not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{32}", expected):
                    return _error("请刷新后核对连接设置版本。", "invalid_runtime_connections", 400)
            status = connections.save(changes, include_options=True, expected_revision=expected)
    except RuntimeConnectionConflict:
        return _error("连接设置版本已变化。请刷新并核对后重新操作。", "runtime_connections_conflict", 409)
    except RuntimeConnectionValidationError as error:
        return _error("请检查连接信息格式。", "invalid_runtime_connections", 400, field_errors=error.field_errors)
    except RuntimeConnectionReadOnly as error:
        field_errors = dict.fromkeys(error.fields, "该连接由启动环境变量管理。")
        return _error(
            "启动环境中的连接由部署者管理。", "runtime_connections_read_only", 409, field_errors=field_errors,
        )
    except RuntimeConnectionStorageError:
        return _error("暂时无法确认本机连接设置，请刷新核对后再操作。", "runtime_connections_storage_failed", 503)
    for key, result in check_runtime_connections().items():
        status[key].update(result)
        lifecycle = status["lifecycle"][key]
        lifecycle["check_reason"] = {
            "connected": None,
            "disconnected": f"{key}_check_failed",
            "not_configured": f"{key}_not_configured",
        }.get(result["status"], "check_unknown")
    # 数据库引擎是当前进程实际使用的引擎，避免将待重启地址误报为已生效。
    engine = settings.DATABASES["default"]["ENGINE"].rsplit(".", 1)[-1]
    status["database"]["engine"] = "sqlite" if engine == "sqlite3" else "mysql" if engine == "mysql" else "unknown"
    return JsonResponse({**status, "csrf_token": get_token(request)})
