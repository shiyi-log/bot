"""光帆管理只接收明确声明的 JSON 字段。"""

from rest_framework import serializers

from botcore.lightsail.client import available_regions
from botcore.models import LightsailAccount


class AccountOutput(serializers.ModelSerializer):
    class Meta:
        model = LightsailAccount
        fields = ("id", "name", "region", "enabled", "access_key_hint", "version", "updated_at")


class StrictInput(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data).difference(self.fields):
            raise serializers.ValidationError({"detail": "请求包含未知字段或格式不正确。"})
        return super().to_internal_value(data)


class RegionalInput(StrictInput):
    region = serializers.CharField(max_length=40)

    def validate_region(self, value):
        if value not in available_regions():
            raise serializers.ValidationError("请选择有效的光帆区域。")
        return value


class AccountInput(RegionalInput):
    name = serializers.CharField(max_length=80)
    enabled = serializers.BooleanField(default=True)
    access_key_id = serializers.RegexField(r"\A(?!ASIA)[A-Za-z0-9]{16,128}\Z", write_only=True)
    secret_access_key = serializers.RegexField(r"\A[A-Za-z0-9/+=]{16,128}\Z", write_only=True)

    def validate(self, attrs):
        if ("access_key_id" in attrs) != ("secret_access_key" in attrs):
            raise serializers.ValidationError("请同时填写 Access Key ID 和 Secret Access Key。")
        if "enabled" in attrs and type(self.initial_data.get("enabled", True)) is not bool:
            raise serializers.ValidationError("启用状态必须为布尔值。")
        return attrs


class VersionInput(StrictInput):
    version = serializers.IntegerField(min_value=1, max_value=2**63 - 2)


class AccountPatch(AccountInput, VersionInput):
    def validate(self, attrs):
        if "version" not in attrs or len(attrs) < 2:
            raise serializers.ValidationError("请提供当前版本和需要更新的字段。")
        return super().validate(attrs)


class Scope(RegionalInput, VersionInput):
    pass


class Operation(Scope):
    request_id = serializers.UUIDField()
    name = serializers.RegexField(r"\A[a-zA-Z0-9][a-zA-Z0-9._-]*[a-zA-Z0-9]\Z", max_length=255, trim_whitespace=False)
    confirm = serializers.BooleanField()

    def validate_confirm(self, value):
        if self.initial_data.get("confirm") is not True:
            raise serializers.ValidationError("请明确确认云端操作。")
        return value


class CreateInstance(Operation):
    zone = serializers.CharField(max_length=64)
    blueprint_id = serializers.CharField(max_length=255)
    bundle_id = serializers.CharField(max_length=255)
    price = serializers.DecimalField(max_digits=12, decimal_places=4, min_value=0)


class InstanceAction(Operation):
    identity = serializers.RegexField(r"\A[0-9a-f]{64}\Z")
    action = serializers.ChoiceField(choices=("start", "stop", "reboot", "delete"))
    confirm_name = serializers.CharField(max_length=255, required=False, trim_whitespace=False)

    def validate(self, attrs):
        if attrs["action"] == "delete" and self.initial_data.get("confirm_name") != attrs["name"]:
            raise serializers.ValidationError({"confirm_name": "请完整输入要删除的实例名。"})
        return attrs
