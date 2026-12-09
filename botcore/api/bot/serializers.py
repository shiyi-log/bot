import re

from rest_framework import serializers

from botcore.crypto import encrypt_text
from botcore.models import (
    TelegramBot,
    TelegramBotButton,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUser,
)


class TelegramBotSerializer(serializers.ModelSerializer):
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
            "welcome_enabled", "welcome_message", "clone_enabled", "credential_configured",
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


class TelegramBotButtonSerializer(serializers.ModelSerializer):
    bot_name = serializers.CharField(source="bot.name", read_only=True)

    class Meta:
        model = TelegramBotButton
        fields = [
            "id", "bot", "bot_name", "text", "url", "module", "row", "position", "enabled",
            "created_at", "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate(self, attrs):
        """合并原值与更新值后校验按钮目标。"""
        module = attrs.get("module", getattr(self.instance, "module", ""))
        url = attrs.get("url", getattr(self.instance, "url", ""))
        if module and url:
            raise serializers.ValidationError({"url": "Clear the URL when choosing a module."})
        if not module and not url:
            raise serializers.ValidationError({"url": "Enter a URL or choose a module."})
        return attrs

    def validate_row(self, value):
        if not 1 <= value <= 20:
            raise serializers.ValidationError("Row must be between 1 and 20.")
        return value

    def validate_position(self, value):
        if not 1 <= value <= 8:
            raise serializers.ValidationError("Position must be between 1 and 8.")
        return value


class TelegramUserSerializer(serializers.ModelSerializer):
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
    group_telegram_id = serializers.IntegerField(source="group.telegram_id", read_only=True)
    group_title = serializers.CharField(source="group.title", read_only=True)
    telegram_user_id = serializers.IntegerField(source="user.telegram_id", read_only=True)

    class Meta:
        model = TelegramGroupMember
        fields = [
            "id", "bot", "bot_name", "group", "group_telegram_id", "group_title", "user", "telegram_user_id",
            "username", "first_name", "last_name", "message_count", "first_spoke_at", "last_spoke_at",
        ]
        read_only_fields = fields
