"""保护启动阶段使用的数据库连接设置。"""

import json

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.http import HttpRequest, JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods

from botcore.api.operator_access import has_superuser_session, is_local_launcher_request
from config.runtime_connections import (
    RuntimeConnectionReadOnly,
    RuntimeConnectionStorageError,
    RuntimeConnectionValidationError,
)


_WRITABLE_FIELDS = {"database_url", "tron_redis_url"}
_MAX_REQUEST_BYTES = 16_384


def _error(message: str, code: str, status: int, **extra) -> JsonResponse:
    return JsonResponse({"detail": message, "code": code, **extra}, status=status)


@sensitive_variables()
def _parse_changes(request: HttpRequest) -> dict[str, str] | None:
    if request.content_type != "application/json":
        return None
    try:
        body = request.body
        if len(body) > _MAX_REQUEST_BYTES:
            return None
        payload = json.loads(body)
    except (RequestDataTooBig, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or not payload or payload.keys() - _WRITABLE_FIELDS:
        return None
    field_errors = {field: "请填写连接字符串。" for field, value in payload.items() if not isinstance(value, str)}
    if field_errors:
        raise RuntimeConnectionValidationError(field_errors)
    return payload


@never_cache
@csrf_protect
@require_http_methods(["GET", "PATCH"])
@sensitive_variables()
def runtime_connections(request: HttpRequest) -> JsonResponse:
    connections = settings.RUNTIME_CONNECTIONS
    if not connections.enabled:
        return _error("当前部署通过启动环境配置数据库连接。", "runtime_connections_unavailable", 403)
    if not (is_local_launcher_request(request) or has_superuser_session(request)):
        return _error("请使用 Django 超级管理员账号打开连接设置。", "runtime_connections_forbidden", 403)

    try:
        if request.method == "GET":
            status = connections.status()
        else:
            changes = _parse_changes(request)
            if changes is None:
                return _error("请提交需要保存的连接设置。", "invalid_runtime_connections", 400)
            status = connections.save(changes)
    except RuntimeConnectionValidationError as error:
        return _error("请检查连接信息格式。", "invalid_runtime_connections", 400, field_errors=error.field_errors)
    except RuntimeConnectionReadOnly as error:
        field_errors = dict.fromkeys(error.fields, "该连接由启动环境变量管理。")
        return _error(
            "启动环境中的连接由部署者管理。", "runtime_connections_read_only", 409, field_errors=field_errors,
        )
    except RuntimeConnectionStorageError:
        return _error("暂时无法读写本机连接设置。", "runtime_connections_storage_failed", 503)
    return JsonResponse({**status, "csrf_token": get_token(request)})
