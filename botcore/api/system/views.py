from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response

from botcore.api.system.serializers import (
    BotSettingsSerializer,
    OperationLogSerializer,
    OperationLogSettingsSerializer,
)
from botcore.models import BotSettings, OperationLog
from botcore.services.dashboard import get_dashboard_summary
from botcore.services.operation_logs import get_log_settings, update_log_settings


class DashboardSummaryView(generics.GenericAPIView):
    backoffice_permissions = "dashboard.read"
    pagination_class = None

    def get(self, request):
        return Response(get_dashboard_summary())


class BotSettingsView(generics.RetrieveUpdateAPIView):
    backoffice_permissions = "settings.manage"
    serializer_class = BotSettingsSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return BotSettings.load()


@method_decorator(never_cache, name="dispatch")
class OperationLogListView(generics.ListAPIView):
    backoffice_permissions = "logs.read"
    queryset = OperationLog.objects.all()
    serializer_class = OperationLogSerializer
    filter_backends = []


@method_decorator(never_cache, name="dispatch")
class OperationLogSettingsView(generics.GenericAPIView):
    backoffice_permissions = "logs.manage"
    serializer_class = OperationLogSettingsSerializer
    parser_classes = [JSONParser]

    def get(self, request: Request) -> Response:
        return Response(self.get_serializer(get_log_settings()).data)

    def patch(self, request: Request) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        settings = update_log_settings(**serializer.validated_data)
        return Response(self.get_serializer(settings).data)
