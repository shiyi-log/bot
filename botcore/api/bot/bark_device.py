"""设备更新只接受版本和只写密钥，错误响应不回显提交值。"""

from django.views.decorators.debug import sensitive_variables
from rest_framework import serializers

from botcore.services.bark import parse_device_key


class BarkDeviceUpdate(serializers.Serializer):
    revision = serializers.RegexField(r"\A[0-9a-f]{64}\Z", trim_whitespace=False, write_only=True)
    device_key = serializers.CharField(max_length=4096, trim_whitespace=False, write_only=True)

    def __repr__(self):
        # DRF 的默认调试表示会包含构造时传入的 data。
        return "BarkDeviceUpdate(<redacted>)"

    @sensitive_variables()
    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) != self.fields.keys() or not all(
            isinstance(value, str) for value in data.values()
        ):
            raise serializers.ValidationError({"detail": "请仅提交当前版本和新的 Bark 设备密钥。"})
        return super().to_internal_value(data)

    @sensitive_variables()
    def validate_device_key(self, value):
        if any(char.isspace() for char in value):
            raise serializers.ValidationError("设备密钥不能含空白字符。")
        try:
            return parse_device_key(value)
        except ValueError:
            raise serializers.ValidationError("请填写完整的 Bark 设备密钥或官方链接。") from None
