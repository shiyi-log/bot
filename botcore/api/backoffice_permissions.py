"""按后台会话和每个端点声明的能力验证请求。"""

from collections.abc import Mapping

from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from botcore.api.operator_access import backoffice_request_capabilities, is_local_backoffice_request


class BackofficeSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        session_auth = super().authenticate(request)
        if session_auth is None and is_local_backoffice_request(request._request):
            self.enforce_csrf(request)
        return session_auth

    def authenticate_header(self, request):
        return "Session"


class BackofficePermission(BasePermission):
    message = "当前账号没有执行此操作的后台权限。"

    def has_permission(self, request, view):
        capabilities = backoffice_request_capabilities(request._request)
        policy = getattr(view, "backoffice_permissions", None)
        if not capabilities or policy is None:
            return False
        if isinstance(policy, str):
            return policy in capabilities
        if isinstance(policy, frozenset):
            # 联合列表允许具备任一读取权限的会话进入，视图按各自权限限定数据来源。
            return not capabilities.isdisjoint(policy)
        method = request.method.lower()
        if request.method == "OPTIONS" or request.method not in view.allowed_methods:
            # 允许已获相关能力的会话接收接口元数据或标准 405。
            return not capabilities.isdisjoint(policy.values())
        action_map = getattr(view, "action_map", None)
        operation = action_map.get(method) if action_map is not None else ("get" if method == "head" else method)
        return policy.get(operation) in capabilities


def require_backoffice_fields(request, manage_capability: str, fields: frozenset[str]) -> None:
    if manage_capability in backoffice_request_capabilities(request._request):
        return
    if isinstance(request.data, Mapping) and not fields.issuperset(request.data):
        raise PermissionDenied("请求包含当前角色无权修改的字段。")
