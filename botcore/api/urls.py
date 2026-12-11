from django.urls import include, path
from rest_framework.routers import DefaultRouter

from botcore.api.accounts.views import TelegramLoginAccountViewSet
from botcore.api.bot.views import (
    TelegramBotButtonViewSet,
    TelegramBotViewSet,
    TelegramGroupMemberViewSet,
    TelegramGroupViewSet,
    TelegramUserViewSet,
)
from botcore.api.private_support import support_session, support_settings
from botcore.api.runtime_connections import runtime_connections
from botcore.api.system.views import (
    BotSettingsView,
    DashboardSummaryView,
    OperationLogListView,
    OperationLogSettingsView,
)
from botcore.api.tron.views import TronAddressViewSet, TronAlertViewSet, TronTransferEventViewSet

router = DefaultRouter()
router.register("bots", TelegramBotViewSet, basename="telegram-bot")
router.register("bot-buttons", TelegramBotButtonViewSet, basename="telegram-bot-button")
router.register("users", TelegramUserViewSet, basename="telegram-user")
router.register("groups", TelegramGroupViewSet, basename="telegram-group")
router.register("members", TelegramGroupMemberViewSet, basename="telegram-group-member")
router.register("telegram-accounts", TelegramLoginAccountViewSet, basename="telegram-login-account")
router.register("tron/addresses", TronAddressViewSet, basename="tron-address")
router.register("tron/events", TronTransferEventViewSet, basename="tron-transfer-event")
router.register("tron/alerts", TronAlertViewSet, basename="tron-alert")

urlpatterns = [
    path("dashboard/summary/", DashboardSummaryView.as_view(), name="dashboard-summary"),
    path("settings/", BotSettingsView.as_view(), name="bot-settings"),
    path("runtime-connections/", runtime_connections, name="runtime-connections"),
    path("logs/", OperationLogListView.as_view(), name="operation-log-list"),
    path("logs/settings/", OperationLogSettingsView.as_view(), name="operation-log-settings"),
    path("private-support/session/", support_session, name="private-support-session"),
    path("private-support/bots/<int:bot_id>/settings/", support_settings, name="private-support-settings"),
    path("", include(router.urls)),
]
