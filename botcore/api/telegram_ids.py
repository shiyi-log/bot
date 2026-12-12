from rest_framework import serializers


MAX_SAFE_JSON_INTEGER = (1 << 53) - 1


class TelegramIdField(serializers.BigIntegerField):
    """将浏览器无法精确读取的 Telegram 标识输出为十进制字符串。"""

    def to_representation(self, value):
        value = super().to_representation(value)
        if isinstance(value, int) and abs(value) > MAX_SAFE_JSON_INTEGER:
            return str(value)
        return value
