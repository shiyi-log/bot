"""通知参数只返回开关、内容范围和地址阈值，不返回用户备注、私聊内容或渠道凭据。"""

from rest_framework import serializers

from botcore.bot.transport import is_valid_update_id
from botcore.private_notices.switches import SWITCH_CATEGORIES, switch_states
from botcore.private_notices.user_settings import UserNotificationSettings
from botcore.services.bark_content import CONTENT_MODES
from botcore.tron.subscription_settings import METRICS, parse_threshold, threshold_text


_MODE_KEYS = {"transfer_enabled", "resource_enabled", "incoming_only"}
_THRESHOLDS = {f"{metric}_threshold": metric for metric in METRICS}


class NotificationSettingsUpdate(serializers.Serializer):
    revision = serializers.RegexField(r"^[0-9a-f]{64}$")
    switches = serializers.DictField(required=False)
    bark_content = serializers.ChoiceField(
        choices=CONTENT_MODES, required=False, error_messages={"invalid_choice": "请选择隐私、摘要或正文。"},
    )
    subscriptions = serializers.ListField(child=serializers.DictField(), required=False)

    def validate_switches(self, values):
        if set(values).difference(SWITCH_CATEGORIES) or any(type(value) is not bool for value in values.values()):
            raise serializers.ValidationError("请为已支持的通知类别指定开启或关闭。")
        return values

    def validate_subscriptions(self, rows):
        entries = {}
        for row in rows:
            entry_id = row.pop("id", None)
            if not is_valid_update_id(entry_id) or entry_id in entries or not row:
                raise serializers.ValidationError("请核对订阅编号，不能重复提交或省略修改项。")
            for key, value in row.items():
                if key in _THRESHOLDS:
                    try:
                        row[key] = parse_threshold(_THRESHOLDS[key], value)
                    except ValueError as error:
                        raise serializers.ValidationError(str(error)) from error
                elif key not in _MODE_KEYS or type(value) is not bool:
                    raise serializers.ValidationError("请核对地址监听参数及开关类型。")
            entries[entry_id] = row
        return entries

    def validate(self, attrs):
        if set(self.initial_data).difference(self.fields) or not isinstance(self.initial_data.get("revision"), str):
            raise serializers.ValidationError({"detail": "请只提交通知参数和原版本。"})
        if not attrs.setdefault("switches", {}) and not attrs.get("subscriptions") and "bark_content" not in attrs:
            raise serializers.ValidationError({"detail": "请至少修改一项通知参数。"})
        attrs.setdefault("subscriptions", {})
        return attrs


def notification_settings_data(settings: UserNotificationSettings) -> dict:
    content = settings.bark_content
    return {
        "revision": settings.revision,
        "switches": switch_states(settings.preference.rules),
        "bark_content": {"mode": content.mode, "pending": content.pending or None} if content else None,
        "subscriptions": [
            {
                "id": item.pk,
                "address": item.address.address,
                "address_enabled": item.address.enabled,
                "transfer_enabled": item.transfer_started_at is not None,
                "resource_enabled": item.resource_started_at is not None,
                "incoming_only": item.incoming_only,
                **{f"{metric}_threshold": threshold_text(item, metric) for metric in METRICS},
            }
            for item in settings.subscriptions
        ],
    }
