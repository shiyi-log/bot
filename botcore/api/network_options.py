"""仅具名员工超级管理员可管理网络连接，响应不返回任何输入凭据或目标映射。"""

import json

from django.core.exceptions import ImproperlyConfigured, RequestDataTooBig
from django.db import DatabaseError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import MethodNotAllowed, NotFound, ParseError
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.api.operator_access import has_superuser_session
from botcore.network_options import FIELDS, OptionConflict, OptionInputError, option_states, save_option


# 覆盖 500 个最长 2048 字符的目标，并为绑定码和 JSON 结构留足空间。
MAX_OPTION_BYTES = 1_200_000


def _unique_fields(pairs):
    # 重复绑定码不得静默选择最后一个地址。
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


class OptionParser(JSONParser):
    @sensitive_variables()
    def parse(self, stream, media_type=None, parser_context=None):
        try:
            raw = stream.read(MAX_OPTION_BYTES + 1)
            if len(raw) > MAX_OPTION_BYTES:
                raise ParseError("网络配置过大。")
            return json.loads(raw, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError, RequestDataTooBig):
            raise ParseError("请提交有效的 JSON，字段和绑定码不能重复。") from None


def _unavailable():
    return Response({"detail": "暂时无法读写网络配置，请刷新并核对版本。"}, status=503)


@method_decorator(never_cache, name="dispatch")
class NetworkOptionsView(APIView):
    backoffice_permissions = "settings.manage"
    parser_classes = [OptionParser]
    renderer_classes = [JSONRenderer]

    def check_permissions(self, request):
        super().check_permissions(request)
        if not (has_superuser_session(request._request) and request.user.is_staff and request.user.get_username().strip()):
            self.permission_denied(request, message="网络配置需要具名员工超级管理员。")

    def get(self, request, key=None):
        if key is not None:
            raise MethodNotAllowed("GET")
        try:
            return Response({"options": option_states()})
        except (DatabaseError, ImproperlyConfigured):
            return _unavailable()

    @sensitive_variables()
    def patch(self, request, key=None):
        if key is None:
            raise MethodNotAllowed("PATCH")
        if key not in FIELDS:
            raise NotFound("网络配置组不存在。")
        data = request.data
        if request.query_params or not isinstance(data, dict) or type(data.get("version")) is not int or not (
            0 <= data["version"] < 2**63 - 1
        ):
            raise ParseError("请在请求正文中提交当前配置版本及修改内容。")
        try:
            changes = {name: value for name, value in data.items() if name != "version"}
            return Response(save_option(key, data["version"], changes, operator_id=request.user.pk))
        except OptionInputError as error:
            return Response({"detail": str(error)}, status=400)
        except OptionConflict:
            return Response({"detail": "网络配置已更新，请刷新后重新确认。"}, status=409)
        except (DatabaseError, ImproperlyConfigured):
            return _unavailable()
