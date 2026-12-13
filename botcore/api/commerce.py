"""按商城订单快照查询并确认人工交付。"""

import re
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER
from botcore.commerce.models import ShopOrder
from botcore.commerce.services import ShopError, format_sun, mark_order_delivered
from botcore.tron.persistence import reserve_sqlite_write


class ShopOrderSerializer(serializers.ModelSerializer):
    bot = serializers.IntegerField(source="account.bot_id")
    bot_name = serializers.CharField(source="account.bot.name")
    telegram_bot_id = serializers.CharField(source="account.telegram_bot_id")
    telegram_user_id = serializers.CharField(source="account.user.telegram_id")
    unit_price = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()

    class Meta:
        model = ShopOrder
        fields = (
            "public_id", "bot", "bot_name", "telegram_bot_id", "telegram_user_id",
            "product_name", "quantity", "currency", "unit_price", "total", "status", "created_at", "delivered_at",
        )

    def get_unit_price(self, order):
        return format_sun(order.unit_price_sun)

    def get_total(self, order):
        return format_sun(order.total_sun)


class OrderFilters(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    status = serializers.ChoiceField(choices=ShopOrder.Status.choices, required=False)
    search = serializers.CharField(max_length=128, allow_blank=True, required=False)


class DeliveryConfirmation(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1)

    def validate(self, attrs):
        if set(self.initial_data) != {"bot"} or type(self.initial_data["bot"]) is not int:
            raise serializers.ValidationError("请只提交订单所属机器人的整数编号。")
        return attrs


class ShopOrderViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = "commerce.orders"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    serializer_class = ShopOrderSerializer
    lookup_field = "public_id"
    # Telegram 订单号省略了连字符，后台同时接受两种完整表示。
    lookup_value_regex = r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})"
    filter_backends = ()
    queryset = ShopOrder.objects.select_related("account__bot", "account__user").only(
        "public_id", "account__bot__name", "account__telegram_bot_id", "account__user__telegram_id",
        "product_name", "quantity", "currency", "unit_price_sun", "total_sun", "status", "created_at", "delivered_at",
    )

    def get_queryset(self):
        orders = super().get_queryset()
        if self.action != "list":
            return orders
        query = OrderFilters(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        filters = query.validated_data
        if "bot" in filters:
            orders = orders.filter(account__bot_id=filters["bot"])
        if "status" in filters:
            orders = orders.filter(status=filters["status"])
        if search := filters.get("search"):
            matches = Q(product_name__icontains=search)
            if search.isascii() and search.isdecimal() and 0 < int(search) <= MAX_TELEGRAM_IDENTIFIER:
                matches |= Q(account__user__telegram_id=int(search))
            if re.fullmatch(self.lookup_value_regex, search):
                matches |= Q(public_id=UUID(search))
            orders = orders.filter(matches)
        return orders

    @action(detail=True, methods=["post"])
    def deliver(self, request, public_id, **kwargs):
        confirmation = DeliveryConfirmation(data=request.data)
        confirmation.is_valid(raise_exception=True)
        with transaction.atomic():
            reserve_sqlite_write(ShopOrder.objects.filter(pk__isnull=True), "status")
            # 请求鉴权后角色仍可能被撤销，锁住当前账号至交付事务完成。
            if not get_user_model().objects.select_for_update().filter(
                pk=request.user.pk, is_active=True, is_staff=True, is_superuser=True,
            ).exists():
                raise PermissionDenied("当前账号无权确认交付。")
            try:
                order = mark_order_delivered(bot_id=confirmation.validated_data["bot"], public_id=UUID(public_id))
            except ShopError as error:
                raise NotFound(str(error)) from error
            return Response(self.get_serializer(self.get_queryset().get(pk=order.pk)).data)
