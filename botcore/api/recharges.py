"""后台充值订单只读查询与当前机器人收款配置。"""

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import IntegrityError
from django.db.models import Case, F, Q, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, serializers, viewsets
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, is_valid_update_id
from botcore.commerce.models import ShopCurrency
from botcore.commerce.recharge_notifications import ShopRechargeNotification
from botcore.commerce.recharges import ShopRechargeRequest
from botcore.commerce.services import format_sun
from botcore.models import TelegramBot
from botcore.services.recharge_addresses import AddressConflict, current_address, save_address


class AmountField(serializers.Field):
    def to_representation(self, value):
        return format_sun(value)


class RechargeNotificationSerializer(serializers.ModelSerializer):
    balance = AmountField(source="balance_sun")

    class Meta:
        model = ShopRechargeNotification
        fields = ("status", "attempts", "next_attempt_at", "sent_at", "last_error", "balance")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.status != ShopRechargeNotification.Status.PENDING:
            data["next_attempt_at"] = None
        return data


class RechargeSerializer(serializers.ModelSerializer):
    bot = serializers.IntegerField(source="account.bot_id")
    bot_name = serializers.CharField(source="account.bot.name")
    telegram_bot_id = serializers.CharField(source="account.telegram_bot_id")
    telegram_user_id = serializers.CharField(source="account.user.telegram_id")
    requested_amount = AmountField(source="requested_amount_sun")
    expected_amount = AmountField(source="expected_amount_sun")
    amount = AmountField(source="amount_sun")
    event_index = serializers.IntegerField(source="receipt_index")
    block_number = serializers.CharField(source="receipt_block")
    block_timestamp = serializers.DateTimeField(source="receipt_time")
    status = serializers.CharField(source="effective_status")
    notification = RechargeNotificationSerializer(read_only=True, allow_null=True)

    class Meta:
        model = ShopRechargeRequest
        fields = (
            "order_number", "bot", "bot_name", "telegram_bot_id", "telegram_user_id", "is_automatic",
            "requested_amount", "expected_amount", "amount", "currency", "status", "display_status",
            "receiving_address", "tx_id", "event_index", "block_number", "block_timestamp", "created_at",
            "expires_at", "credited_at", "reviewed_at", "notification",
        )


class RechargeFilters(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    status = serializers.ChoiceField(choices=ShopRechargeRequest.Status.choices, required=False)
    currency = serializers.ChoiceField(choices=ShopCurrency.choices, required=False)
    search = serializers.CharField(max_length=128, allow_blank=True, required=False)


@method_decorator(never_cache, name="dispatch")
class RechargeViewSet(viewsets.ReadOnlyModelViewSet):
    backoffice_permissions = "commerce.recharges"
    serializer_class = RechargeSerializer
    renderer_classes = [JSONRenderer]
    lookup_field = "order_number"
    lookup_value_regex = r"[A-Z0-9]{1,32}"
    filter_backends = ()
    queryset = ShopRechargeRequest.objects.select_related("account__bot", "account__user", "notification").only(
        "account__bot__name", "account__telegram_bot_id", "account__user__telegram_id", "order_number",
        "requested_amount_sun", "expected_amount_sun", "amount_sun", "currency", "status", "receiving_address",
        "tx_id", "created_at", "expires_at", "credited_at", "reviewed_at", "notification__balance_sun",
        "notification__status", "notification__attempts", "notification__next_attempt_at", "notification__sent_at",
        "notification__last_error",
    )

    def get_queryset(self):
        query = RechargeFilters(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        filters = query.validated_data
        # 即使扫块服务尚未清理过期单，也按有效期展示和筛选。旧单可从原 SQL 事件补齐区块信息。
        orders = super().get_queryset().annotate(
            effective_status=Case(
                When(status="pending", expires_at__lte=timezone.now(), then=Value("expired")), default=F("status"),
            ),
            receipt_index=Coalesce("redis_event_index", "event__event_index"),
            receipt_block=Coalesce("block_number", "event__block_number"),
            receipt_time=Coalesce("block_timestamp", "event__block_timestamp"),
        )
        if "bot" in filters:
            orders = orders.filter(account__bot_id=filters["bot"])
        if "status" in filters:
            orders = orders.filter(effective_status=filters["status"])
        if "currency" in filters:
            orders = orders.filter(currency=filters["currency"])
        if search := filters.get("search"):
            matches = Q(order_number=search.upper()) | Q(tx_id=search.lower()) | Q(receiving_address=search)
            if search.isascii() and search.isdecimal() and 0 < int(search) <= MAX_TELEGRAM_IDENTIFIER:
                matches |= Q(account__user__telegram_id=int(search))
            orders = orders.filter(matches)
        return orders


class RechargeBotSerializer(serializers.ModelSerializer):
    telegram_bot_id = serializers.CharField(source="telegram_id")

    class Meta:
        model = TelegramBot
        fields = ("id", "name", "telegram_bot_id")


class BotFilters(serializers.Serializer):
    id = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    search = serializers.CharField(max_length=128, allow_blank=True, required=False)


@method_decorator(never_cache, name="dispatch")
class RechargeBotList(generics.ListAPIView):
    backoffice_permissions = "commerce.recharges"
    serializer_class = RechargeBotSerializer
    renderer_classes = [JSONRenderer]
    filter_backends = ()
    queryset = TelegramBot.objects.only("id", "name", "telegram_id")

    def get_queryset(self):
        query = BotFilters(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        filters = query.validated_data
        bots = super().get_queryset()
        if "id" in filters:
            bots = bots.filter(pk=filters["id"])
        if search := filters.get("search"):
            matches = Q(name__icontains=search)
            if search.isascii() and search.isdecimal() and 0 < int(search) <= MAX_TELEGRAM_IDENTIFIER:
                matches |= Q(pk=int(search)) | Q(telegram_id=int(search))
            bots = bots.filter(matches)
        return bots


class AddressUpdate(serializers.Serializer):
    telegram_bot_id = serializers.RegexField(r"^[1-9][0-9]{0,18}$")
    address = serializers.CharField(max_length=34)
    enabled = serializers.BooleanField()
    previous_address = serializers.CharField(max_length=34, allow_blank=True)
    previous_enabled = serializers.BooleanField()

    def validate(self, attrs):
        if set(self.initial_data) != set(self.fields) or any(
            type(self.initial_data[key]) is not type(value) for key, value in attrs.items()
        ):
            raise serializers.ValidationError("请只提交机器人身份、收款地址、启用状态与原配置，并核对字段类型。")
        return attrs


def _address_response(bot, config):
    return Response({
        "bot": bot.pk, "telegram_bot_id": str(bot.telegram_id) if is_valid_update_id(bot.telegram_id) else None,
        "address": config.address if config else "", "enabled": config.enabled if config else False,
    })


@method_decorator(never_cache, name="dispatch")
class RechargeAddressView(APIView):
    backoffice_permissions = "commerce.orders"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def get(self, request, bot_id):
        bot = generics.get_object_or_404(TelegramBot.objects.only("telegram_id"), pk=bot_id)
        return _address_response(bot, current_address(bot))

    def put(self, request, bot_id):
        update = AddressUpdate(data=request.data)
        update.is_valid(raise_exception=True)
        try:
            config = save_address(bot_id=bot_id, operator_id=request.user.pk, **update.validated_data)
        except TelegramBot.DoesNotExist:
            raise NotFound("未找到机器人。") from None
        except ModelValidationError as error:
            raise serializers.ValidationError(error.message_dict) from error
        except AddressConflict as error:
            return Response({"detail": str(error)}, status=409)
        except IntegrityError:
            return Response({"detail": "收款地址已被占用或配置冲突，请刷新后核对。"}, status=409)
        return _address_response(config.bot, config)
