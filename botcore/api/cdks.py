"""管理商品码、充值码和各机器人充值码渠道。"""

from decimal import Decimal
from functools import cached_property
from uuid import UUID

from django.db.models import Q
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.api.commerce_reports import AmountField
from botcore.api.operator_access import is_local_backoffice_request
from botcore.api.pagination import StandardPagination
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER
from botcore.commerce.cdk import (
    MAX_CDK_COUNT, CdkError, issue_product_codes, issue_recharge_codes, revoke_code, set_recharge_cdk_enabled,
)
from botcore.commerce.models import ShopCdkBatch, ShopCdkCode, ShopCdkSettings, ShopCurrency
from botcore.commerce.services import MAX_AMOUNT_SUN
from botcore.models import TelegramBot


class CdkFilters(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER, required=False)
    product = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER, required=False)
    request_id = serializers.UUIDField(required=False)
    kind = serializers.ChoiceField(choices=ShopCdkBatch.Kind.choices, required=False)
    status = serializers.ChoiceField(choices=("active", "expired", "revoked", "redeemed"), required=False)

    @classmethod
    def parse(cls, params):
        query = cls(data=params.dict())
        for field in query.fields:
            if len(params.getlist(field)) > 1:
                raise serializers.ValidationError({field: "请只传入一个值。"})
        query.is_valid(raise_exception=True)
        return query.validated_data


class CdkIssuerInput(serializers.Serializer):
    telegram_bot_id = serializers.RegexField(r"^[1-9][0-9]{0,18}\Z", trim_whitespace=False, required=False)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or data.keys() - self.fields.keys():
            raise serializers.ValidationError({"detail": "请只提交允许的 CDK 字段。"})
        if "telegram_bot_id" in data and not isinstance(data["telegram_bot_id"], str):
            raise serializers.ValidationError({"telegram_bot_id": "请用十进制字符串提交机器人身份。"})
        return super().to_internal_value(data)

    def validate_telegram_bot_id(self, value):
        if int(value) > MAX_TELEGRAM_IDENTIFIER:
            raise serializers.ValidationError("机器人身份超出范围。")
        return int(value)


class ExpiryField(serializers.DateTimeField):
    def enforce_timezone(self, value):
        if timezone.is_naive(value):
            raise serializers.ValidationError("过期时间必须是带时区的日期时间。")
        return super().enforce_timezone(value)


class GenerateBase(CdkIssuerInput):
    bot = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER, source="bot_id")
    count = serializers.IntegerField(min_value=1, max_value=MAX_CDK_COUNT)
    request_id = serializers.UUIDField()
    expires_at = ExpiryField(required=False, allow_null=True)

    def to_internal_value(self, data):
        result = super().to_internal_value(data)
        if any(type(data[key]) is not int for key in ("bot", "count")):
            raise serializers.ValidationError({"detail": "机器人编号和生成数量必须是整数。"})
        if not isinstance(data["request_id"], str):
            raise serializers.ValidationError({"request_id": "请求编号必须是 UUID 字符串。"})
        return result


class ProductCodeBatchInput(GenerateBase):
    product = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER, source="product_id")

    def to_internal_value(self, data):
        result = super().to_internal_value(data)
        if type(data.get("product")) is not int:
            raise serializers.ValidationError({"product": "商品编号必须是整数。"})
        return result


class RechargeCodeBatchInput(GenerateBase):
    currency = serializers.ChoiceField(choices=ShopCurrency.choices)
    amount = serializers.RegexField(r"^[0-9]{1,13}(?:\.[0-9]{1,6})?\Z", trim_whitespace=False, source="amount_sun")

    def to_internal_value(self, data):
        result = super().to_internal_value(data)
        if type(data.get("currency")) is not str or type(data.get("amount")) is not str:
            raise serializers.ValidationError({"detail": "充值币种和金额必须使用字符串。"})
        return result

    def validate_amount(self, value):
        amount = int(Decimal(value) * 1_000_000)
        if not 0 < amount <= MAX_AMOUNT_SUN:
            raise serializers.ValidationError("充值金额须大于零且不超过 9223372036854.775807。")
        return amount


class ShopCdkCodeSerializer(serializers.ModelSerializer):
    bot = serializers.IntegerField(source="batch.bot_id")
    telegram_bot_id = serializers.CharField(source="batch.telegram_bot_id")
    kind = serializers.CharField(source="batch.kind")
    batch = serializers.IntegerField(source="batch_id")
    product = serializers.IntegerField(source="batch.product_id", allow_null=True)
    product_name = serializers.CharField(source="batch.product.name", allow_null=True)
    currency = serializers.CharField(source="batch.currency", allow_null=True)
    amount = AmountField(source="batch.amount_sun", allow_null=True)
    expires_at = serializers.DateTimeField(source="batch.expires_at", allow_null=True)
    redeemed_at = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = ShopCdkCode
        fields = (
            "id", "batch", "bot", "telegram_bot_id", "kind", "product", "product_name", "currency", "amount",
            "code_suffix", "created_at", "expires_at", "revoked_at", "redeemed_at", "status",
        )

    def get_redeemed_at(self, code):
        return code.redemption.created_at if hasattr(code, "redemption") else None

    def get_status(self, code):
        if hasattr(code, "redemption"):
            return "redeemed"
        if code.revoked_at is not None:
            return "revoked"
        if code.batch.expires_at is not None and code.batch.expires_at <= self.context["status_at"]:
            return "expired"
        return "active"


@method_decorator(never_cache, name="dispatch")
class ShopCdkViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = {
        "list": "commerce.orders.read",
        "retrieve": "commerce.orders.read",
        "generate_product": "commerce.products.manage",
        "generate_recharge": "commerce.orders",
        "revoke": "commerce.orders",
    }
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    serializer_class = ShopCdkCodeSerializer
    filter_backends = ()
    pagination_class = StandardPagination
    lookup_field = "pk"
    lookup_value_regex = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"

    @cached_property
    def status_at(self):
        # ViewSet 每次请求单独实例化，分页统计、筛选和各行状态共用这个时间。
        return timezone.now()

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "status_at": self.status_at}

    def get_queryset(self):
        filters = CdkFilters.parse(self.request.query_params) if self.action == "list" else {}
        codes = ShopCdkCode.objects.select_related("batch__product", "redemption")
        if "bot" in filters:
            codes = codes.filter(batch__bot_id=filters["bot"])
        if "request_id" in filters:
            codes = codes.filter(batch__request_id=filters["request_id"])
        if "product" in filters:
            codes = codes.filter(batch__product_id=filters["product"])
        if "kind" in filters:
            codes = codes.filter(batch__kind=filters["kind"])
        if status := filters.get("status"):
            if status == "redeemed":
                codes = codes.filter(redemption__isnull=False)
            elif status == "revoked":
                codes = codes.filter(revoked_at__isnull=False, redemption__isnull=True)
            elif status == "expired":
                codes = codes.filter(batch__expires_at__lte=self.status_at, revoked_at__isnull=True, redemption__isnull=True)
            else:
                codes = codes.filter(revoked_at__isnull=True, redemption__isnull=True).filter(
                    Q(batch__expires_at__gt=self.status_at) | Q(batch__expires_at__isnull=True)
                )
        return codes.order_by("-created_at", "-pk")

    @action(detail=False, methods=["post"], url_path="generate-product")
    def generate_product(self, request):
        return self._generate(request, ProductCodeBatchInput(data=request.data), issue_product_codes)

    @action(detail=False, methods=["post"], url_path="generate-recharge")
    def generate_recharge(self, request):
        return self._generate(request, RechargeCodeBatchInput(data=request.data), issue_recharge_codes)

    def _generate(self, request, payload, issue):
        payload.is_valid(raise_exception=True)
        try:
            issued = issue(
                **payload.validated_data,
                operator_id=request.user.pk if request.user.is_authenticated else None,
                local_access=is_local_backoffice_request(request._request),
            )
        except CdkError as error:
            if error.code in {"already_created", "identity_conflict"}:
                return Response({"detail": str(error)}, status=409)
            if error.code == "generation_failed":
                return Response({"detail": str(error)}, status=503)
            raise serializers.ValidationError({"detail": str(error)}) from error
        return Response({
            "batch": issued.batch.pk, "kind": issued.batch.kind, "count": len(issued.codes),
            "expires_at": issued.batch.expires_at, "codes": list(issued.codes),
        }, status=201)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        if (
            not isinstance(request.data, dict) or set(request.data) != {"bot"}
            or type(request.data["bot"]) is not int or not 0 < request.data["bot"] <= MAX_TELEGRAM_IDENTIFIER
        ):
            raise serializers.ValidationError({"bot": "请提交当前机器人的整数编号。"})
        try:
            code = revoke_code(
                bot_id=request.data["bot"], code_id=UUID(pk),
                operator_id=request.user.pk if request.user.is_authenticated else None,
                local_access=is_local_backoffice_request(request._request),
            )
        except CdkError as error:
            if error.code == "missing":
                raise NotFound(str(error)) from error
            return Response({"detail": str(error)}, status=409)
        return Response(self.get_serializer(code).data)


class CdkSettingsInput(CdkIssuerInput):
    recharge_enabled = serializers.BooleanField(source="enabled")

    def to_internal_value(self, data):
        result = super().to_internal_value(data)
        if type(data.get("recharge_enabled")) is not bool:
            raise serializers.ValidationError({"detail": "充值码渠道开关必须为布尔值。"})
        return result


@method_decorator(never_cache, name="dispatch")
class CdkSettingsView(APIView):
    backoffice_permissions = "commerce.orders"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def get(self, request, bot_id):
        bot = generics.get_object_or_404(TelegramBot.objects.only("telegram_id"), pk=bot_id)
        enabled = ShopCdkSettings.objects.filter(bot=bot, telegram_bot_id=bot.telegram_id, recharge_enabled=True).exists()
        return Response({
            "bot": bot.pk, "telegram_bot_id": str(bot.telegram_id) if bot.telegram_id else None,
            "recharge_enabled": enabled,
        })

    def put(self, request, bot_id):
        payload = CdkSettingsInput(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            settings = set_recharge_cdk_enabled(
                bot_id=bot_id, **payload.validated_data,
                operator_id=request.user.pk if request.user.is_authenticated else None,
                local_access=is_local_backoffice_request(request._request),
            )
        except CdkError as error:
            if error.code == "target":
                raise NotFound(str(error)) from error
            if error.code == "identity_conflict":
                return Response({"detail": str(error)}, status=409)
            raise serializers.ValidationError({"detail": str(error)}) from error
        return Response({
            "bot": settings.bot_id, "telegram_bot_id": str(settings.telegram_bot_id),
            "recharge_enabled": settings.recharge_enabled,
        })
