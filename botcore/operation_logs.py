from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, serializers
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response

from botcore.models import OperationLog
from botcore.services.operation_logs import get_log_settings, update_log_settings


class OperationLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = OperationLog
        fields = ("id", "created_at", "resource", "action", "status_code", "duration_ms")
        read_only_fields = fields


class LogSwitchField(serializers.BooleanField):
    def to_internal_value(self, value: object) -> bool:
        if not isinstance(value, bool):
            raise serializers.ValidationError("日志开关必须为 JSON 布尔值。")
        return value


class OperationLogSettingsSerializer(serializers.Serializer):
    operation_log_enabled = LogSwitchField(required=False)
    tron_scan_log_enabled = LogSwitchField(required=False)

    def validate(self, attrs: dict[str, bool]) -> dict[str, bool]:
        if not attrs:
            raise serializers.ValidationError("请提供至少一个日志开关。")
        return attrs


@method_decorator(never_cache, name="dispatch")
class OperationLogListView(generics.ListAPIView):
    queryset = OperationLog.objects.all()
    serializer_class = OperationLogSerializer
    filter_backends = []


@method_decorator(never_cache, name="dispatch")
class OperationLogSettingsView(generics.GenericAPIView):
    serializer_class = OperationLogSettingsSerializer
    parser_classes = [JSONParser]

    def get(self, request: Request) -> Response:
        return Response(self.get_serializer(get_log_settings()).data)

    def patch(self, request: Request) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        settings = update_log_settings(**serializer.validated_data)
        return Response(self.get_serializer(settings).data)
