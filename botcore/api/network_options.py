"""仅具名员工超级管理员可管理网络连接，响应不返回任何输入凭据或目标映射。"""

from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import MethodNotAllowed, NotFound, ParseError
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.api.configuration_json import SwitchParser
from botcore.api.operator_access import can_manage_network
from botcore.network_options import FIELDS, OptionConflict, OptionInputError, option_states, save_option


class OptionParser(SwitchParser):
    # 覆盖 500 个最长 2048 字符的目标，并为绑定码和 JSON 结构留足空间。
    max_bytes = 1_200_000


def _unavailable():
    return Response({"detail": "暂时无法读写网络配置，请刷新并核对版本。"}, status=503)


@method_decorator(never_cache, name="dispatch")
class NetworkOptionsView(APIView):
    backoffice_permissions = "settings.manage"
    parser_classes = [OptionParser]
    renderer_classes = [JSONRenderer]

    def check_permissions(self, request):
        super().check_permissions(request)
        if not can_manage_network(request._request):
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
