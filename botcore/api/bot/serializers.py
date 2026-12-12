import re
from datetime import timedelta

from django.db import IntegrityError, models, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound

from botcore.api.telegram_ids import TelegramIdField
from botcore.crypto import encrypt_text
from botcore.models import (
    TelegramBot,
    TelegramBotButton,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUser,
)


class TelegramBotSerializer(serializers.ModelSerializer):
    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        models.BigIntegerField: TelegramIdField,
    }
    token = serializers.CharField(
        source="token_ciphertext", write_only=True, required=False, allow_blank=True,
        max_length=256,
    )
    credential_configured = serializers.SerializerMethodField()
    credential_source = serializers.SerializerMethodField()
    button_count = serializers.SerializerMethodField()
    clone_count = serializers.SerializerMethodField()
    cloned_from = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = TelegramBot
        fields = [
            "id", "name", "telegram_name", "username", "telegram_id", "token_env_var", "token", "enabled",
            "welcome_enabled", "welcome_message", "reply_keyboard_visible", "inline_buttons_visible",
            "clone_enabled", "credential_configured",
            "credential_source", "button_count",
            "clone_count", "cloned_from", "created_at", "updated_at",
        ]
        read_only_fields = ["telegram_name", "created_at", "updated_at"]

    def get_credential_configured(self, obj):
        return bool(obj.resolve_token())

    def get_credential_source(self, obj):
        if obj.token_ciphertext:
            return "stored"
        if obj.resolve_token():
            return "environment"
        return None

    def get_button_count(self, obj):
        if hasattr(obj, "button_count"):
            return obj.button_count
        return obj.buttons.count()

    def get_clone_count(self, obj):
        return obj.clones.count()

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save(update_fields=[*validated_data, "updated_at"])
        instance.refresh_from_db()
        return instance

    def validate_token(self, value):
        if value and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", value):
            raise serializers.ValidationError("Enter a valid Telegram bot token.")
        return encrypt_text(value)

    def validate_token_env_var(self, value):
        if not value:
            return None
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", value):
            raise serializers.ValidationError("Use an uppercase environment variable name, for example BOT_MAIN_TOKEN.")
        return value


class TelegramBotButtonConflict(APIException):
    status_code = 409
    default_detail = "按钮配置已变更，请刷新后重试。"
    default_code = "button_conflict"


class TelegramBotButtonWriteQuery(serializers.Serializer):
    bot = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    expected_updated_at = serializers.DateTimeField(
        required=False, input_formats=("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"),
    )


def update_current_button(button: TelegramBotButton, **changes) -> None:
    """把归属和版本放入同一条写语句，避免校验后再发生的移交或编辑。"""
    scope = TelegramBotButton.objects.filter(pk=button.pk, bot_id=button.bot_id)
    if not scope.filter(updated_at=button.updated_at).update(**changes):
        if not scope.exists():
            raise NotFound()
        raise TelegramBotButtonConflict()


class TelegramBotButtonSerializer(serializers.ModelSerializer):
    bot_name = serializers.CharField(source="bot.name", read_only=True)
    placement_label = serializers.CharField(source="get_placement_display", read_only=True)

    class Meta:
        model = TelegramBotButton
        fields = [
            "id", "bot", "bot_name", "text", "url", "module", "placement", "placement_label",
            "row", "position", "enabled", "created_at", "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]
        validators = []

    def validate(self, attrs):
        """合并原值与更新值后校验按钮目标。"""
        module = attrs.get("module", getattr(self.instance, "module", ""))
        url = attrs.get("url", getattr(self.instance, "url", ""))
        if module and url:
            raise serializers.ValidationError({"url": "Clear the URL when choosing a module."})
        if not module and not url:
            raise serializers.ValidationError({"url": "Enter a URL or choose a module."})
        self._validate_layout(attrs)
        return attrs

    def _validate_layout(self, attrs):
        button = self.instance or TelegramBotButton()
        placement = attrs.get("placement", button.placement)
        text = attrs.get("text", button.text)
        is_keyboard = placement == TelegramBotButton.Placement.KEYBOARD
        if is_keyboard and text.lstrip().startswith("/"):
            raise serializers.ValidationError({"text": "底部键盘文字不能以 / 开头。"})

        buttons = TelegramBotButton.objects.filter(
            bot=attrs.get("bot", button.bot_id), placement=placement,
        ).exclude(pk=button.pk)
        if buttons.filter(row=attrs.get("row", button.row), position=attrs.get("position", button.position)).exists():
            raise serializers.ValidationError({"position": "该显示位置的行列已被使用。"})
        if is_keyboard and attrs.get("enabled", button.enabled) and buttons.filter(text=text, enabled=True).exists():
            raise serializers.ValidationError({"text": "该机器人已启用相同文字的底部键盘按钮。"})

    def save(self, **kwargs):
        try:
            with transaction.atomic():
                return super().save(**kwargs)
        except IntegrityError:
            # 事务回滚后重新检查数据库，给并发占用返回对应的表单错误。
            self._validate_layout({**self.validated_data, **kwargs})
            raise

    def update(self, instance, validated_data):
        # 同一微秒内的连续保存或系统时钟回拨也需要产生新版本。
        version = max(timezone.now(), instance.updated_at + timedelta(microseconds=1))
        update_current_button(instance, **validated_data, updated_at=version)
        instance.refresh_from_db()
        return instance

    def validate_row(self, value):
        if not 1 <= value <= 20:
            raise serializers.ValidationError("Row must be between 1 and 20.")
        return value

    def validate_position(self, value):
        if not 1 <= value <= 8:
            raise serializers.ValidationError("Position must be between 1 and 8.")
        return value


class TelegramUserSerializer(serializers.ModelSerializer):
    telegram_id = TelegramIdField(read_only=True)
    display_name = serializers.SerializerMethodField()

    class Meta:
        model = TelegramUser
        fields = [
            "id", "telegram_id", "username", "first_name", "last_name", "display_name",
            "language_code", "is_bot", "is_active", "message_count", "first_seen_at", "last_seen_at",
        ]
        read_only_fields = fields

    def get_display_name(self, obj):
        return " ".join(part for part in [obj.first_name, obj.last_name] if part) or obj.username or str(obj.telegram_id)


class TelegramGroupSerializer(serializers.ModelSerializer):
    telegram_id = TelegramIdField(read_only=True)
    member_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = TelegramGroup
        fields = [
            "id", "telegram_id", "title", "username", "group_type", "is_active",
            "message_count", "member_count", "first_seen_at", "last_seen_at",
        ]
        read_only_fields = fields


class TelegramGroupMemberSerializer(serializers.ModelSerializer):
    bot_name = serializers.CharField(source="bot.name", read_only=True, default="")
    group_telegram_id = TelegramIdField(source="group.telegram_id", read_only=True)
    group_title = serializers.CharField(source="group.title", read_only=True)
    telegram_user_id = TelegramIdField(source="user.telegram_id", read_only=True)

    class Meta:
        model = TelegramGroupMember
        fields = [
            "id", "bot", "bot_name", "group", "group_telegram_id", "group_title", "user", "telegram_user_id",
            "username", "first_name", "last_name", "message_count", "first_spoke_at", "last_spoke_at",
        ]
        read_only_fields = fields
