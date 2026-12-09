from rest_framework import generics
from rest_framework.response import Response

from botcore.api.system.serializers import BotSettingsSerializer
from botcore.models import BotSettings
from botcore.services.dashboard import get_dashboard_summary


class DashboardSummaryView(generics.GenericAPIView):
    pagination_class = None

    def get(self, request):
        return Response(get_dashboard_summary())


class BotSettingsView(generics.RetrieveUpdateAPIView):
    serializer_class = BotSettingsSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return BotSettings.load()
