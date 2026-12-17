"""后台模块开关管理。"""

from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.modules import MODULES, module_states, set_module


@method_decorator(never_cache, name="dispatch")
class ModuleList(APIView):
    backoffice_permissions = "modules.manage"

    def get(self, request):
        return Response({"modules": module_states()})


@method_decorator(never_cache, name="dispatch")
class ModuleDetail(APIView):
    backoffice_permissions = "modules.manage"
    parser_classes = [JSONParser]

    def patch(self, request, key):
        if key not in MODULES:
            raise NotFound("模块不存在。")
        data = request.data
        if (
            not isinstance(data, dict) or set(data) != {"enabled", "version"}
            or type(data["enabled"]) is not bool or type(data["version"]) is not int
            or not 0 <= data["version"] < 2**63 - 1
        ):
            raise ValidationError({"detail": "请提供模块开关和当前版本。"})
        if not set_module(key, **data):
            return Response({"detail": "开关已被修改，请刷新后重试。"}, status=409)
        return Response({"modules": module_states()})
