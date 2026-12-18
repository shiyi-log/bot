"""只向有运行设置权限的操作者提供冻结预警源及群播配置。"""

from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, is_valid_update_id
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.freeze_config import availability
from botcore.tron.freeze_settings import (
    FreezeSettingsConflict, FreezeSettingsSnapshot, create_broadcast, delete_broadcast, read_settings, update_sources,
)


class _Update(serializers.Serializer):
    version = serializers.RegexField(r"^[a-f0-9]{64}\Z", trim_whitespace=False)

    def validate(self, attrs):
        if self.initial_data.keys() != attrs.keys() or any(
            type(self.initial_data[k]) is not type(v) for k, v in attrs.items()
        ):
            raise serializers.ValidationError({"detail": "请核对提交的字段和参数类型。"})
        return attrs


class _Sources(_Update):
    pending_enabled = serializers.BooleanField()
    sentinel_account = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER, allow_null=True)


class _Broadcast(_Update):
    address_id = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER)
    address = serializers.CharField(trim_whitespace=False, max_length=34)
    group_id = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER)
    chat_id = serializers.RegexField(r"^-[1-9][0-9]{0,18}\Z", trim_whitespace=False)

    def validate_address(self, value):
        if not is_valid_tron_address(value):
            raise serializers.ValidationError("请核对 TRON 地址。")
        return value

    def validate_chat_id(self, value):
        chat_id = int(value)
        if chat_id < -(1 << 63) or chat_id >= 0:
            raise serializers.ValidationError("请提供范围内的群组 chat ID。")
        return value


def _response(snapshot: FreezeSettingsSnapshot) -> Response:
    def group_info(row, chat_id):
        return {
            "bot_name": row.bot.name, "title": row.title or row.group.title, "chat_id": str(chat_id),
        }

    return Response({
        "version": snapshot.version,
        "pending_enabled": snapshot.settings.pending_enabled,
        "sentinel_account": snapshot.settings.sentinel_account_id,
        **availability(),
        "accounts": [
            {"id": pk, "name": f"@{account.username}" if account.username else f"账号 #{pk}"}
            for pk, account in snapshot.accounts.items()
        ],
        "groups": [
            {"id": pk, **group_info(row, row.group.telegram_id)} for pk, row in snapshot.groups.items()
        ],
        "broadcasts": [
            {
                "id": row.pk, "address_id": row.address_id, "address": row.address_value,
                "group_id": row.bot_group_id, **group_info(row.bot_group, row.chat_id),
            }
            for row in snapshot.broadcasts
        ],
    })


def _apply(serializer, operation):
    serializer.is_valid(raise_exception=True)
    try:
        return _response(operation(**serializer.validated_data))
    except FreezeSettingsConflict as error:
        return Response({"detail": str(error)}, status=409)


@method_decorator(never_cache, name="dispatch")
class _FreezeView(APIView):
    backoffice_permissions = "settings.manage"
    parser_classes = [JSONParser]


class FreezeSettingsView(_FreezeView):
    def get(self, request):
        return _response(read_settings())

    def patch(self, request):
        return _apply(_Sources(data=request.data), update_sources)


class FreezeBroadcastList(_FreezeView):
    def post(self, request):
        return _apply(_Broadcast(data=request.data), create_broadcast)


class FreezeBroadcastDetail(_FreezeView):
    def delete(self, request, pk):
        if not is_valid_update_id(pk):
            raise NotFound()
        return _response(delete_broadcast(pk))
