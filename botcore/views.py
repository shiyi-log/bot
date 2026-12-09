import logging
import re

from django.db import transaction
from django.db.models import Count
from django.utils.text import slugify
from rest_framework import generics, mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from .models import (
    BotSettings,
    TelegramBot,
    TelegramBotButton,
    TelegramGroup,
    TelegramGroupMember,
    TelegramLoginAccount,
    TelegramUser,
    TronAddress,
    TronAlert,
    TronTransferEvent,
)
from .serializers import (
    BotSettingsSerializer,
    TelegramBotButtonSerializer,
    TelegramBotSerializer,
    TelegramGroupSerializer,
    TelegramGroupMemberSerializer,
    TelegramLoginAccountSerializer,
    TelegramLoginCodeInput,
    TelegramLoginPasswordInput,
    TelegramLoginStartInput,
    TelegramUserSerializer,
    TronAddressSerializer,
    TronAlertSerializer,
    TronTransferEventSerializer,
)
from .services import telegram_account_login
from .services.dashboard import get_dashboard_summary
from .services.telegram_accounts import TelegramAccountError
from .services.tron import (
    TronAddressChanged,
    TronConfigurationError,
    TronSnapshotFetchError,
    check_address,
    configure_tron_provider,
)

logger = logging.getLogger(__name__)


class DashboardSummaryView(generics.GenericAPIView):
    pagination_class = None

    def get(self, request):
        return Response(get_dashboard_summary())


class BotSettingsView(generics.RetrieveUpdateAPIView):
    serializer_class = BotSettingsSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return BotSettings.load()


class TelegramUserViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TelegramUser.objects.all()
    serializer_class = TelegramUserSerializer
    filterset_fields = ["is_active", "is_bot", "language_code"]
    search_fields = ["telegram_id", "username", "first_name", "last_name"]
    ordering_fields = ["telegram_id", "first_seen_at", "last_seen_at", "message_count"]


class TelegramGroupViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TelegramGroup.objects.annotate(
        member_count=Count("members__user", distinct=True),
    ).order_by("-last_seen_at")
    serializer_class = TelegramGroupSerializer
    filterset_fields = ["is_active", "group_type"]
    search_fields = ["telegram_id", "title", "username"]
    ordering_fields = ["telegram_id", "first_seen_at", "last_seen_at", "message_count"]


class TelegramGroupMemberViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TelegramGroupMember.objects.select_related("bot", "group", "user")
    serializer_class = TelegramGroupMemberSerializer
    filterset_fields = {
        "bot": ["exact"],
        "group": ["exact"],
        "group__telegram_id": ["exact"],
        "user": ["exact"],
        "user__telegram_id": ["exact"],
    }
    search_fields = [
        "group__telegram_id", "group__title", "user__telegram_id",
        "username", "first_name", "last_name",
    ]
    ordering_fields = ["first_spoke_at", "last_spoke_at", "message_count"]


class TelegramLoginAccountViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    queryset = TelegramLoginAccount.objects.all()
    serializer_class = TelegramLoginAccountSerializer
    search_fields = [
        "phone",
        "telegram_id",
        "username",
        "first_name",
        "last_name",
        "label",
    ]

    @action(detail=False, methods=["post"], url_path="login/start")
    def login_start(self, request):
        try:
            data = TelegramLoginStartInput(data=request.data)
            data.is_valid(raise_exception=True)
            step = telegram_account_login.start_login(**data.validated_data)
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return self._step_response(step)

    @action(detail=False, methods=["post"], url_path="login/code")
    def login_code(self, request):
        data = TelegramLoginCodeInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            step = telegram_account_login.submit_code(**data.validated_data)
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return self._step_response(step)

    @action(detail=False, methods=["post"], url_path="login/password")
    def login_password(self, request):
        data = TelegramLoginPasswordInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            step = telegram_account_login.submit_password(**data.validated_data)
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return self._step_response(step)

    @action(detail=True, methods=["post"], url_path="check")
    def check(self, request, *args, **kwargs):
        try:
            account = telegram_account_login.check_account(self.get_object())
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return Response(self.get_serializer(account).data)

    def _step_response(self, step):
        return Response({
            "account": self.get_serializer(step.account).data,
            "account_id": step.account.pk,
            "next_step": step.next_step,
        })

    @staticmethod
    def _error_response(exc):
        status_code = status.HTTP_400_BAD_REQUEST
        if exc.code in {"network_disabled", "credentials_missing", "invalid_api_id"}:
            status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        elif exc.code == "flood_wait":
            status_code = status.HTTP_429_TOO_MANY_REQUESTS
        elif exc.code in {"timeout", "network_error", "telegram_error", "invalid_login_result"}:
            status_code = status.HTTP_502_BAD_GATEWAY
        elif exc.code in {"attempt_conflict", "database_busy"}:
            status_code = status.HTTP_409_CONFLICT
        response = {"detail": telegram_account_login.safe_error_message(exc.message)}
        if exc.retry_after is not None:
            response["retry_after"] = exc.retry_after
        return Response(response, status=status_code)


class TelegramBotViewSet(viewsets.ModelViewSet):
    queryset = TelegramBot.objects.annotate(button_count=Count("buttons")).order_by("name", "id")
    serializer_class = TelegramBotSerializer
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    filterset_fields = ["enabled"]
    search_fields = ["name", "username", "telegram_id", "token_env_var"]
    ordering_fields = ["name", "created_at", "updated_at"]

    def perform_update(self, serializer: TelegramBotSerializer) -> None:
        enabled = serializer.validated_data.get("enabled")
        bot = serializer.save()
        if enabled is None:
            return

        bot_id = bot.pk
        state = "true" if enabled else "false"
        action_label = "启动" if enabled else "停止"
        transaction.on_commit(lambda: logger.info(
            "bot.enabled_saved bot_id=%s enabled=%s 已保存机器人%s配置。",
            bot_id, state, action_label,
        ))

    @action(detail=True, methods=["post"], url_path="clone")
    def clone(self, request, *args, **kwargs):
        source = self.get_object()
        if not source.clone_enabled:
            return Response(
                {"detail": "Cloning is disabled for this bot."},
                status=status.HTTP_403_FORBIDDEN,
            )
        requested_name = str(request.data.get("name", "")).strip()
        requested_env_var = str(request.data.get("token_env_var", "")).strip().upper()
        billing_plan = str(request.data.get("billing_plan", "standard")).strip() or "standard"
        if len(requested_name) > 128:
            raise serializers.ValidationError({"name": "Name must be 128 characters or fewer."})
        if requested_env_var and not re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", requested_env_var):
            raise serializers.ValidationError({"token_env_var": "Use an uppercase environment variable name."})
        if requested_env_var and TelegramBot.objects.filter(token_env_var=requested_env_var).exists():
            raise serializers.ValidationError({"token_env_var": "This environment variable name is already in use."})

        with transaction.atomic():
            clone = TelegramBot.objects.create(
                name=requested_name or f"{source.name} 副本",
                username="",
                telegram_id=None,
                token_env_var=requested_env_var or self._next_clone_env_var(source),
                enabled=False,
                welcome_enabled=source.welcome_enabled,
                welcome_message=source.welcome_message,
                clone_enabled=source.clone_enabled,
                cloned_from=source,
            )
            TelegramBotButton.objects.bulk_create([
                TelegramBotButton(
                    bot=clone,
                    text=button.text,
                    url=button.url,
                    row=button.row,
                    position=button.position,
                    enabled=button.enabled,
                )
                for button in source.buttons.all()
            ])

        data = TelegramBotSerializer(clone, context=self.get_serializer_context()).data
        data["billing"] = {
            "status": "reserved",
            "plan": billing_plan,
            "provider": "billing-not-configured",
            "message": "Clone billing integration is reserved and not charged in this template.",
        }
        return Response(data, status=status.HTTP_201_CREATED)

    @staticmethod
    def _next_clone_env_var(source):
        base = slugify(source.name).replace("-", "_").upper() or "BOT"
        base = re.sub(r"[^A-Z0-9_]", "_", base)[:42].strip("_") or "BOT"
        index = 1
        while True:
            candidate = f"{base}_CLONE_{source.pk}_{index}"
            if not TelegramBot.objects.filter(token_env_var=candidate).exists():
                return candidate
            index += 1


class TelegramBotButtonViewSet(viewsets.ModelViewSet):
    queryset = TelegramBotButton.objects.select_related("bot")
    serializer_class = TelegramBotButtonSerializer
    filterset_fields = ["bot", "enabled"]
    search_fields = ["text", "url", "bot__name"]
    ordering_fields = ["row", "position", "created_at", "updated_at"]


class TronAddressViewSet(viewsets.ModelViewSet):
    queryset = TronAddress.objects.all()
    serializer_class = TronAddressSerializer
    filterset_fields = ["enabled", "status"]
    search_fields = ["address", "label"]
    ordering_fields = ["created_at", "updated_at", "last_checked_at", "balance_sun"]

    @action(detail=True, methods=["post"])
    def check(self, request, pk=None):
        try:
            provider, _ = configure_tron_provider()
        except TronConfigurationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            address = check_address(self.get_object(), provider)
        except TronAddressChanged as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except TronSnapshotFetchError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(self.get_serializer(address).data)


class TronTransferEventViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TronTransferEvent.objects.all()
    serializer_class = TronTransferEventSerializer
    filterset_fields = ["currency", "block_number", "from_address", "to_address"]
    search_fields = ["tx_id", "from_address", "to_address", "contract_address"]
    ordering_fields = ["block_number", "block_timestamp", "created_at"]


class TronAlertViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TronAlert.objects.select_related("address")
    serializer_class = TronAlertSerializer
    filterset_fields = ["alert_type", "address", "block_number"]
    search_fields = ["tx_id", "address__address", "address__label"]
    ordering_fields = ["created_at", "block_number"]
