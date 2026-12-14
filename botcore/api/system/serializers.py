import os
import re

from rest_framework import serializers

from botcore.api.telegram_ids import MAX_SAFE_JSON_INTEGER
from botcore.models import BotSettings, OperationLog
from botcore.services.bot_settings import update_bot_settings
from botcore.tron.providers import parse_tron_api_keys, resolve_tron_api_key


class ResourceThresholdField(serializers.Field):
    """用十进制字符串返回资源阈值，避免浏览器读写大整数时丢失精度。"""

    def to_representation(self, value):
        return str(value)

    def to_internal_value(self, data):
        if type(data) is int and 0 <= data <= MAX_SAFE_JSON_INTEGER:
            return data
        if isinstance(data, str) and re.fullmatch(r"0|[1-9][0-9]{0,18}", data):
            value = int(data)
            if value <= 2**63 - 1:
                return value
        raise serializers.ValidationError("请输入 0 至 9223372036854775807 的整数，大整数请用十进制字符串。")


class BotSettingsSerializer(serializers.ModelSerializer):
    telegram_api_hash_configured = serializers.SerializerMethodField()
    telegram_api_hash_preview = serializers.SerializerMethodField()
    telegram_api_hash = serializers.CharField(write_only=True, required=False, allow_blank=True)
    tron_api_key_configured = serializers.SerializerMethodField()
    tron_api_key_preview = serializers.SerializerMethodField()
    tron_api_key_previews = serializers.SerializerMethodField()
    tron_api_key_source = serializers.SerializerMethodField()
    tron_api_key = serializers.CharField(write_only=True, required=False, allow_blank=True)
    tron_api_key_append = serializers.CharField(write_only=True, required=False, allow_blank=True)
    tron_default_energy_threshold = ResourceThresholdField(required=False)
    tron_default_bandwidth_threshold = ResourceThresholdField(required=False)

    class Meta:
        model = BotSettings
        fields = [
            "telegram_api_id", "telegram_api_hash", "telegram_api_hash_configured",
            "telegram_api_hash_preview",
            "tron_monitor_enabled", "tron_api_url", "tron_api_key_env_var",
            "tron_api_key", "tron_api_key_append", "tron_api_key_configured",
            "tron_api_key_preview", "tron_api_key_previews", "tron_api_key_source",
            "tron_poll_interval", "tron_default_energy_threshold", "tron_default_bandwidth_threshold",
            "updated_at",
        ]
        read_only_fields = [
            "telegram_api_hash_configured", "telegram_api_hash_preview",
            "tron_api_key_configured", "tron_api_key_preview", "tron_api_key_previews",
            "tron_api_key_source", "updated_at",
        ]

    def get_telegram_api_hash_configured(self, obj):
        return bool(self._telegram_api_hash_value(obj))

    def get_telegram_api_hash_preview(self, obj):
        return self._masked_preview(self._telegram_api_hash_value(obj))

    @staticmethod
    def _telegram_api_hash_value(obj):
        return obj.telegram_api_hash_plain.strip() or os.getenv("TELEGRAM_API_HASH", "").strip()

    def get_tron_api_key_configured(self, obj):
        return bool(parse_tron_api_keys(resolve_tron_api_key(obj)))

    def get_tron_api_key_preview(self, obj):
        keys = parse_tron_api_keys(resolve_tron_api_key(obj))
        return self._masked_preview(keys[0]) if keys else ""

    def get_tron_api_key_previews(self, obj):
        return [self._masked_preview(key) for key in parse_tron_api_keys(resolve_tron_api_key(obj))]

    def get_tron_api_key_source(self, obj):
        if not self.get_tron_api_key_configured(obj):
            return None
        return "stored" if obj.tron_api_key.strip() else "environment"

    @staticmethod
    def _masked_preview(value):
        if not value:
            return ""
        if len(value) <= 6:
            return "*" * len(value)
        return f"{value[:3]}***{value[-3:]}"

    def update(self, instance, validated_data):
        append_keys = validated_data.pop("tron_api_key_append", "")
        return update_bot_settings(instance.pk, validated_data, tron_api_key_append=append_keys)

    def validate(self, attrs):
        if "tron_api_key" in attrs and "tron_api_key_append" in attrs:
            raise serializers.ValidationError({"tron_api_key_append": "请选择追加或替换密钥。"})
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not instance.telegram_api_id.strip():
            environment_api_id = os.getenv("TELEGRAM_API_ID", "").strip()
            if environment_api_id.isdecimal() and int(environment_api_id) > 0:
                data["telegram_api_id"] = environment_api_id
        return data

    def validate_telegram_api_id(self, value):
        value = value.strip()
        if value and (not value.isdecimal() or int(value) <= 0):
            raise serializers.ValidationError("Telegram API ID must be a positive integer.")
        return value

    def validate_tron_api_url(self, value):
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise serializers.ValidationError("TRON API URL must use http:// or https://.")
        return value

    def validate_tron_api_key_env_var(self, value):
        value = value.strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", value):
            raise serializers.ValidationError(
                "Use an uppercase environment variable name, for example TRONGRID_API_KEY."
            )
        return value

    def validate_tron_poll_interval(self, value):
        if not 5 <= value <= 3600:
            raise serializers.ValidationError("Polling interval must be between 5 and 3600 seconds.")
        return value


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
