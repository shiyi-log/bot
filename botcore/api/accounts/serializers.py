from collections.abc import Mapping

from rest_framework import serializers

from botcore.api.telegram_ids import TelegramIdField
from botcore.models import TelegramLoginAccount
from botcore.services.telegram_accounts import normalize_phone


class TelegramLoginAccountSerializer(serializers.ModelSerializer):
    telegram_id = TelegramIdField(read_only=True)
    has_session = serializers.SerializerMethodField()
    last_error = serializers.SerializerMethodField()

    class Meta:
        model = TelegramLoginAccount
        fields = [
            "id", "label", "phone", "telegram_id", "username", "first_name",
            "last_name", "status", "has_session", "last_error", "last_checked_at",
            "created_at", "updated_at",
        ]
        read_only_fields = fields

    def get_has_session(self, obj):
        return bool(obj.session_string_plain)

    def get_last_error(self, obj):
        return " ".join(obj.last_error.split())[:500]


def _login_request(data):
    if not isinstance(data, Mapping):
        raise serializers.ValidationError({"detail": "A login request must be an object."})
    return data


def _login_account_input(account_id):
    if isinstance(account_id, bool):
        account_id = None
    try:
        account_id = int(account_id)
    except (TypeError, ValueError, OverflowError):
        raise serializers.ValidationError({"account_id": "A valid account ID is required."})
    account = TelegramLoginAccount.objects.filter(pk=account_id).first()
    if account is None:
        raise serializers.ValidationError({"account_id": "Account does not exist."})
    return account


class TelegramLoginStartInput(serializers.BaseSerializer):
    def to_internal_value(self, data):
        data = _login_request(data)
        phone = normalize_phone(data.get("phone", ""))
        label = str(data.get("label", "")).strip()
        if len(label) > 128:
            raise serializers.ValidationError({"label": "Ensure this field has no more than 128 characters."})
        return {"phone": phone, "label": label}


class TelegramLoginCodeInput(serializers.BaseSerializer):
    def to_internal_value(self, data):
        data = _login_request(data)
        account = _login_account_input(data.get("account_id"))
        code = str(data.get("code", "")).strip()
        if not code:
            raise serializers.ValidationError({"detail": "验证码不能为空。"})
        return {"account": account, "code": code}


class TelegramLoginPasswordInput(serializers.BaseSerializer):
    def to_internal_value(self, data):
        data = _login_request(data)
        account = _login_account_input(data.get("account_id"))
        password = str(data.get("password", ""))
        if not password:
            raise serializers.ValidationError({"detail": "二级密码不能为空。"})
        return {"account": account, "password": password}
