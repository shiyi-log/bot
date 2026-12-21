"""后台管理商城商品，查询按账户和商品归属的订阅。"""

import re
import sqlite3
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import OperationalError
from django.db.models import Case, Q, Value, When
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from botcore.api.commerce import ORDER_NUMBER_PATTERN
from botcore.api.commerce_reports import AmountField, CommerceSearchFilters
from botcore.api.operator_access import is_local_backoffice_request
from botcore.api.pagination import StandardPagination
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER
from botcore.commerce.models import (
    MAX_PRODUCT_POSITION, MAX_PRODUCT_ROW, MAX_SUBSCRIPTION_DAYS, ShopCurrency, ShopProduct, ShopSubscription,
)
from botcore.commerce.products import ProductConflict, product_version, save_product
from botcore.commerce.services import MAX_AMOUNT_SUN, MAX_QUANTITY
from botcore.models import TelegramBot


class ProductPagination(StandardPagination):
    page_size = 50


class ProductFilters(CommerceSearchFilters):
    enabled = serializers.BooleanField(required=False)
    kind = serializers.ChoiceField(choices=("ordinary", "subscription"), required=False)


class ProductSerializer(serializers.ModelSerializer):
    bot_name = serializers.CharField(source="bot.name")
    telegram_bot_id = serializers.CharField(source="bot.telegram_id", read_only=True, allow_null=True)
    price = AmountField(source="price_sun")
    version = serializers.SerializerMethodField()

    class Meta:
        model = ShopProduct
        fields = (
            "id", "bot", "bot_name", "telegram_bot_id", "name", "description", "currency", "price", "stock",
            "sort_order", "row", "position", "subscription_days", "cdk_enabled", "enabled", "version",
        )

    def get_version(self, product):
        return product_version(product)


class ProductInput(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    name = serializers.CharField(max_length=128)
    description = serializers.CharField(max_length=500, allow_blank=True, default="")
    currency = serializers.ChoiceField(choices=ShopCurrency.choices)
    price = serializers.RegexField(
        r"^[0-9]{1,13}(?:\.[0-9]{1,6})?\Z", source="price_sun", trim_whitespace=False,
        error_messages={"invalid": "请输入十进制价格，最多保留六位小数。"},
    )
    stock = serializers.IntegerField(min_value=0, max_value=MAX_QUANTITY, default=None, allow_null=True)
    row = serializers.IntegerField(min_value=1, max_value=MAX_PRODUCT_ROW, required=False)
    position = serializers.IntegerField(min_value=1, max_value=MAX_PRODUCT_POSITION, required=False)
    sort_order = serializers.IntegerField(min_value=0, max_value=2**31 - 1, required=False)
    subscription_days = serializers.IntegerField(min_value=0, max_value=MAX_SUBSCRIPTION_DAYS, default=0)
    cdk_enabled = serializers.BooleanField(default=False)
    enabled = serializers.BooleanField(default=True)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or data.keys() - self.fields.keys():
            raise serializers.ValidationError({"detail": "请只提交允许的商品字段。"})
        # 价格不能经由客户端浮点数传递，库存与订阅天数也不能接受布尔值或小数字符串。
        types = {
            "bot": int, "stock": int, "sort_order": int, "row": int, "position": int,
            "subscription_days": int, "cdk_enabled": bool, "enabled": bool,
        }
        for key, value in data.items():
            if key == "stock" and value is None:
                continue
            if type(value) is not types.get(key, str):
                raise serializers.ValidationError({key: "请核对字段类型。"})
        return super().to_internal_value(data)

    def validate_price(self, value):
        amount = int(Decimal(value) * 1_000_000)
        if not 0 < amount <= MAX_AMOUNT_SUN:
            raise serializers.ValidationError("价格须大于零且不超过 9223372036854.775807。")
        return amount


class ProductSlotQuery(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1)


class ProductCreate(ProductInput):
    request_id = serializers.UUIDField()


class ProductEdit(ProductInput):
    version = serializers.CharField(max_length=128, trim_whitespace=False)

    def validate(self, attrs):
        if not {"bot", "version"}.issubset(attrs) or len(attrs) == 2:
            raise serializers.ValidationError("请提交商品所属机器人、版本及待修改字段。")
        return attrs


@method_decorator(never_cache, name="dispatch")
class ProductViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = "commerce.products.manage"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    serializer_class = ProductSerializer
    pagination_class = ProductPagination
    filter_backends = ()
    lookup_value_regex = r"[1-9][0-9]{0,18}"

    def get_queryset(self):
        filters = ProductFilters.parse(self.request.query_params)
        products = ShopProduct.objects.select_related("bot").only(
            "bot__name", "bot__telegram_id", "name", "description", "currency", "price_sun", "stock",
            "sort_order", "row", "position", "subscription_days", "cdk_enabled", "enabled",
        )
        if "bot" in filters:
            products = products.filter(bot_id=filters["bot"])
        if "enabled" in filters:
            products = products.filter(enabled=filters["enabled"])
        if filters.get("kind") == "subscription":
            products = products.filter(subscription_days__gt=0)
        elif filters.get("kind") == "ordinary":
            products = products.filter(subscription_days=0)
        if search := filters.get("search"):
            products = products.filter(Q(name__icontains=search) | Q(description__icontains=search))
        return products

    @action(detail=False, methods=["get"], url_path="next-slot")
    def next_slot(self, request):
        query = ProductSlotQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        bot = query.validated_data["bot"]
        if len(request.query_params.getlist("bot")) != 1:
            raise serializers.ValidationError({"bot": "请只选择一个机器人。"})
        if not TelegramBot.objects.filter(pk=bot).exists():
            raise NotFound("未找到指定机器人。")
        row, position = ShopProduct.next_slot(bot)
        return Response({"bot": bot, "row": row, "position": position})

    def create(self, request, **kwargs):
        return self._save(request, ProductCreate(data=request.data))

    def partial_update(self, request, pk, **kwargs):
        return self._save(request, ProductEdit(data=request.data, partial=True), int(pk))

    def _save(self, request, payload, product_id=None):
        payload.is_valid(raise_exception=True)
        try:
            product, created = save_product(
                product_id=product_id, operator_id=request.user.pk,
                local_access=is_local_backoffice_request(request._request), **payload.validated_data,
            )
        except (TelegramBot.DoesNotExist, ShopProduct.DoesNotExist):
            raise NotFound("未找到指定机器人或其商品。") from None
        except ModelValidationError as error:
            raise serializers.ValidationError(error.message_dict) from error
        except ProductConflict as error:
            return Response({"detail": str(error)}, status=409)
        except OperationalError as error:
            code = getattr(error.__cause__, "sqlite_errorcode", None)
            if not isinstance(code, int) or (code & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return Response({"detail": "商品更新冲突，请刷新后重试。"}, status=409)
        return Response(self.get_serializer(product).data, status=201 if created else 200)


class SubscriptionFilters(CommerceSearchFilters):
    status = serializers.ChoiceField(choices=("active", "expired"), required=False)


class SubscriptionSerializer(serializers.ModelSerializer):
    bot = serializers.IntegerField(source="account.bot_id")
    bot_name = serializers.CharField(source="account.bot.name")
    telegram_bot_id = serializers.CharField(source="account.telegram_bot_id")
    telegram_user_id = serializers.CharField(source="account.user.telegram_id")
    product_name = serializers.CharField(source="latest_order.product_name")
    latest_order = serializers.UUIDField(source="latest_order.public_id")
    latest_quantity = serializers.IntegerField(source="latest_order.quantity")
    subscription_days = serializers.IntegerField(source="latest_order.subscription_days")
    status = serializers.CharField()

    class Meta:
        model = ShopSubscription
        fields = (
            "id", "bot", "bot_name", "telegram_bot_id", "telegram_user_id", "product", "product_name",
            "starts_at", "expires_at", "status", "latest_order", "latest_quantity", "subscription_days",
        )


@method_decorator(never_cache, name="dispatch")
class SubscriptionList(generics.ListAPIView):
    backoffice_permissions = "commerce.subscriptions.read"
    renderer_classes = [JSONRenderer]
    serializer_class = SubscriptionSerializer
    pagination_class = ProductPagination
    filter_backends = ()

    def get_queryset(self):
        filters = SubscriptionFilters.parse(self.request.query_params)
        subscriptions = ShopSubscription.objects.select_related(
            "account__bot", "account__user", "latest_order",
        ).only(
            "account__bot__name", "account__telegram_bot_id", "account__user__telegram_id", "product_id",
            "starts_at", "expires_at", "latest_order__public_id", "latest_order__product_name",
            "latest_order__subscription_days", "latest_order__quantity",
        ).annotate(status=Case(
            When(expires_at__gt=timezone.now(), then=Value("active")), default=Value("expired"),
        ))
        if "bot" in filters:
            subscriptions = subscriptions.filter(account__bot_id=filters["bot"])
        if status := filters.get("status"):
            subscriptions = subscriptions.filter(status=status)
        if search := filters.get("search"):
            matches = Q(product__name__icontains=search) | Q(latest_order__product_name__icontains=search)
            if search.isascii() and search.isdecimal() and 0 < int(search) <= MAX_TELEGRAM_IDENTIFIER:
                matches |= Q(account__user__telegram_id=int(search))
            if re.fullmatch(ORDER_NUMBER_PATTERN, search):
                matches |= Q(latest_order__public_id=UUID(search))
            subscriptions = subscriptions.filter(matches)
        return subscriptions
