import logging
import re

from django.db import transaction
from django.db.models import Count, F
from django.db.models.deletion import ProtectedError
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from botcore.api.backoffice_permissions import require_backoffice_fields
from botcore.api.bot.serializers import (
    TelegramBotButtonConflict,
    TelegramBotButtonSerializer,
    TelegramBotButtonWriteQuery,
    TelegramBotSerializer,
    TelegramGroupMemberSerializer,
    TelegramGroupSerializer,
    TelegramUserSerializer,
    update_current_button,
)
from botcore.api.operator_access import backoffice_request_capabilities
from botcore.bot.admin_operations import clone_bot
from botcore.models import (
    TelegramBot,
    TelegramBotButton,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUser,
)

# Preserve the component name used by the existing runtime event.
logger = logging.getLogger("botcore.views")

_OPERATOR_BOT_UPDATE_FIELDS = frozenset({
    "name", "enabled", "welcome_enabled", "welcome_message", "reply_keyboard_visible", "inline_buttons_visible",
})


class _OperatorTelegramBotSerializer(TelegramBotSerializer):
    class Meta(TelegramBotSerializer.Meta):
        fields = tuple(field for field in TelegramBotSerializer.Meta.fields if field not in {"token", "token_env_var"})


class TelegramBotViewSet(viewsets.ModelViewSet):
    backoffice_permissions = {
        "list": "bots.read", "retrieve": "bots.read", "partial_update": "bots.operate",
        "create": "bots.manage", "update": "bots.manage", "destroy": "bots.manage", "clone": "bots.manage",
    }
    queryset = TelegramBot.objects.annotate(button_count=Count("buttons")).order_by("name", "id")
    serializer_class = TelegramBotSerializer
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    filterset_fields = ["enabled"]
    search_fields = ["name", "telegram_name", "username", "telegram_id"]
    ordering_fields = ["name", "created_at", "updated_at"]

    def get_serializer_class(self):
        if "bots.manage" in backoffice_request_capabilities(self.request._request):
            return self.serializer_class
        return _OperatorTelegramBotSerializer

    def filter_queryset(self, queryset):
        if "bots.manage" in backoffice_request_capabilities(self.request._request):
            self.search_fields = [*type(self).search_fields, "token_env_var"]
        return super().filter_queryset(queryset)

    def partial_update(self, request, *args, **kwargs):
        require_backoffice_fields(request, "bots.manage", _OPERATOR_BOT_UPDATE_FIELDS)
        return super().partial_update(request, *args, **kwargs)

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

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {"detail": "该机器人关联商城记录，无法删除。可以停用该机器人。"},
                status=status.HTTP_409_CONFLICT,
            )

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

        clone = clone_bot(
            source, requested_name=requested_name, requested_env_var=requested_env_var,
        )

        data = TelegramBotSerializer(clone, context=self.get_serializer_context()).data
        # TODO: 接入真实计费系统后，由计费服务提供计划与状态。
        data["billing"] = {
            "status": "reserved",
            "plan": billing_plan,
            "provider": "billing-not-configured",
            "message": "Clone billing integration is reserved and not charged in this template.",
        }
        return Response(data, status=status.HTTP_201_CREATED)


class TelegramBotButtonViewSet(viewsets.ModelViewSet):
    backoffice_permissions = {
        "list": "buttons.read", "retrieve": "buttons.read", "create": "buttons.manage",
        "update": "buttons.manage", "partial_update": "buttons.manage", "destroy": "buttons.manage",
    }
    queryset = TelegramBotButton.objects.select_related("bot")
    serializer_class = TelegramBotButtonSerializer
    filterset_fields = ["bot", "enabled", "placement"]
    search_fields = ["text", "url", "bot__name"]
    ordering_fields = ["row", "position", "created_at", "updated_at"]

    def get_object(self):
        if self.action not in {"update", "partial_update", "destroy"}:
            return super().get_object()

        params = self.request.query_params
        conditions = TelegramBotButtonWriteQuery(data=params.dict())
        for field in conditions.fields:
            if len(params.getlist(field)) > 1:
                raise serializers.ValidationError({field: "请只传入一个值。"})
        conditions.is_valid(raise_exception=True)
        expected = conditions.validated_data

        # 写入按原归属比对。原机器人已删除时也应返回 404，避免筛选器先校验外键。
        self.filterset_fields = ["enabled", "placement"]
        button = super().get_object()
        if "bot" in expected and button.bot_id != expected["bot"]:
            raise NotFound()
        if "expected_updated_at" in expected and button.updated_at != expected["expected_updated_at"]:
            raise TelegramBotButtonConflict()
        return button

    @transaction.atomic
    def perform_destroy(self, instance):
        # 条件更新取得写锁，确保 SQLite 也能在同一事务内安全删除已匹配的记录。
        update_current_button(instance, updated_at=F("updated_at"))
        super().perform_destroy(instance)


class TelegramUserViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = "directory.read"
    queryset = TelegramUser.objects.all()
    serializer_class = TelegramUserSerializer
    filterset_fields = ["is_active", "is_bot", "language_code"]
    search_fields = ["telegram_id", "username", "first_name", "last_name"]
    ordering_fields = ["telegram_id", "first_seen_at", "last_seen_at", "message_count"]


class TelegramGroupViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = "directory.read"
    queryset = TelegramGroup.objects.annotate(
        member_count=Count("members__user", distinct=True),
    ).order_by("-last_seen_at")
    serializer_class = TelegramGroupSerializer
    filterset_fields = ["is_active", "group_type"]
    search_fields = ["telegram_id", "title", "username"]
    ordering_fields = ["telegram_id", "first_seen_at", "last_seen_at", "message_count"]


class TelegramGroupMemberViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = "directory.read"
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
