"""商城订单和充值单共用的人工处理状态接口。"""

import sqlite3

from django.db import OperationalError
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from botcore.api.operator_access import is_local_backoffice_request
from botcore.commerce.handling import MAX_HANDLING_VERSION, HandlingConflict, set_order_handling
from botcore.commerce.models import OrderHandlingStatus, ShopOrder


class HandlingUpdate(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    handling_status = serializers.ChoiceField(choices=OrderHandlingStatus.choices)
    handling_version = serializers.IntegerField(min_value=0, max_value=MAX_HANDLING_VERSION)

    def validate(self, attrs):
        if set(self.initial_data) != set(self.fields) or any(
            type(self.initial_data[key]) is not type(value) for key, value in attrs.items()
        ):
            raise serializers.ValidationError("请只提交机器人编号、人工处理状态和版本，并核对字段类型。")
        return attrs


def order_handling_response(request, orders):
    update = HandlingUpdate(data=request.data)
    update.is_valid(raise_exception=True)
    try:
        order = set_order_handling(
            orders, operator_id=request.user.pk, local_access=is_local_backoffice_request(request._request),
            **update.validated_data,
        )
    except orders.model.DoesNotExist:
        raise NotFound("未找到该机器人的订单。") from None
    except HandlingConflict as error:
        return Response({"detail": str(error)}, status=409)
    except OperationalError as error:
        code = getattr(error.__cause__, "sqlite_errorcode", None)
        if not isinstance(code, int) or (code & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        return Response({"detail": "订单更新冲突，请刷新后重试。"}, status=409)
    identifier = {"public_id": str(order.public_id)} if isinstance(order, ShopOrder) else {
        "order_number": order.order_number,
    }
    return Response({
        **identifier, "bot": update.validated_data["bot"],
        "handling_status": order.handling_status, "handling_version": order.handling_version,
    })
