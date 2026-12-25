"""按机器人和用户查询、创建独立余额调整单。"""

import re
import sqlite3
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, serializers
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from botcore.api.commerce_reports import AmountField
from botcore.api.module_middleware import request_disabled_modules
from botcore.api.operator_access import backoffice_request_capabilities
from botcore.api.pagination import StandardPagination
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER
from botcore.commerce.adjustments import AdjustmentConflict, adjust_balance
from botcore.commerce.models import ShopBalanceAdjustment, ShopCurrency
from botcore.commerce.services import MAX_AMOUNT_SUN
from botcore.models import TelegramBot, TelegramBotUser, TelegramUser


class IdentifierField(serializers.IntegerField):
    def to_internal_value(self, data):
        if not re.fullmatch(r"[1-9][0-9]{0,18}", str(data)) or int(data) > MAX_TELEGRAM_IDENTIFIER:
            raise serializers.ValidationError("请核对机器人和用户编号。")
        return int(data)


class BalanceField(serializers.Field):
    def to_internal_value(self, data):
        if not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,6})?", data):
            raise serializers.ValidationError("请输入非负金额，最多保留六位小数。")
        amount = int(Decimal(data) * 1_000_000)
        if amount > MAX_AMOUNT_SUN:
            raise serializers.ValidationError("余额不能超过 9223372036854.775807。")
        return amount


class AdjustmentScope(serializers.Serializer):
    bot = IdentifierField()
    user = IdentifierField()
    telegram_bot_id = IdentifierField()


class AdjustmentInput(AdjustmentScope):
    telegram_user_id = IdentifierField()
    currency = serializers.ChoiceField(choices=ShopCurrency.choices)
    expected_balance = BalanceField()
    target_balance = BalanceField()
    balance_version = serializers.RegexField(r"^[0-9a-f]{64}\Z", trim_whitespace=False)
    request_id = serializers.UUIDField()
    reason = serializers.CharField(trim_whitespace=False)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or data.keys() != self.fields.keys():
            raise serializers.ValidationError({"detail": "请按要求提交全部调账字段，不要附加其他内容。"})
        for field, value in data.items():
            expected = int if field in {"bot", "user"} else str
            if type(value) is not expected:
                raise serializers.ValidationError({field: "请核对调账字段类型。"})
        return super().to_internal_value(data)


class AdjustmentSerializer(serializers.ModelSerializer):
    bot = serializers.IntegerField(source="ledger.account.bot_id")
    user = serializers.IntegerField(source="ledger.account.user_id")
    telegram_bot_id = serializers.CharField(source="ledger.account.telegram_bot_id")
    telegram_user_id = serializers.CharField(source="ledger.account.user.telegram_id")
    currency = serializers.CharField(source="ledger.currency")
    amount = AmountField(source="ledger.amount_sun")
    balance_before = AmountField(source="balance_before_sun")
    balance_after = AmountField(source="balance_after_sun")
    operator = serializers.CharField(source="operator_name")

    class Meta:
        model = ShopBalanceAdjustment
        fields = (
            "public_id", "bot", "user", "telegram_bot_id", "telegram_user_id", "currency",
            "balance_before", "balance_after", "amount", "reason", "operator", "created_at",
        )


@method_decorator(never_cache, name="dispatch")
class BalanceAdjustmentList(generics.GenericAPIView):
    backoffice_permissions = "commerce.orders"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    serializer_class = AdjustmentSerializer
    pagination_class = StandardPagination

    def check_permissions(self, request):
        super().check_permissions(request)
        if "directory.read" not in backoffice_request_capabilities(request._request):
            self.permission_denied(request, message="需要用户目录读取权限。")
        if "directory" in request_disabled_modules(request._request):
            self.permission_denied(request, message="用户目录模块已关闭。")

    def get(self, request):
        params = request.query_params
        scope = AdjustmentScope(data=params.dict())
        if set(params) - {*scope.fields, "page", "page_size"} or any(len(params.getlist(k)) != 1 for k in params):
            raise serializers.ValidationError({"detail": "请只指定一次机器人、用户和分页参数。"})
        scope.is_valid(raise_exception=True)
        target = scope.validated_data
        if not TelegramBotUser.objects.filter(
            bot_id=target["bot"], user_id=target["user"], bot__telegram_id=target["telegram_bot_id"],
        ).exists():
            raise NotFound("未找到当前机器人下的用户。")
        rows = ShopBalanceAdjustment.objects.filter(
            ledger__account__bot_id=target["bot"], ledger__account__telegram_bot_id=target["telegram_bot_id"],
            ledger__account__user_id=target["user"],
        ).select_related("ledger__account__user")
        return self.get_paginated_response(self.get_serializer(self.paginate_queryset(rows), many=True).data)

    def post(self, request):
        if request.query_params:
            raise serializers.ValidationError({"detail": "请只在请求正文中指定调整对象。"})
        update = AdjustmentInput(data=request.data)
        update.is_valid(raise_exception=True)
        try:
            order, created = adjust_balance(operator_id=request.user.pk, **update.validated_data)
        except (TelegramBot.DoesNotExist, TelegramUser.DoesNotExist, TelegramBotUser.DoesNotExist):
            raise NotFound("未找到当前机器人下的用户。") from None
        except ValidationError as error:
            raise serializers.ValidationError({"detail": error.messages[0]}) from error
        except AdjustmentConflict as error:
            return Response({"detail": str(error)}, status=409)
        except OperationalError as error:
            code = getattr(error.__cause__, "sqlite_errorcode", None)
            if not isinstance(code, int) or (code & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return Response({"detail": "账户正在更新，请刷新核对后再试。"}, status=409)
        return Response(self.get_serializer(order).data, status=201 if created else 200)
