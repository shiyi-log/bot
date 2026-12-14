"""在充值详情中核对升级前的交易哈希申请。"""

from django.db import IntegrityError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.api.commerce_reports import AmountField
from botcore.api.operator_access import can_review_commerce
from botcore.commerce.recharges import (
    MAX_EVENT_INDEX,
    RechargeError,
    ShopRechargeRequest,
    confirm_recharge,
    recharge_receipt_options,
    reject_recharge,
    review_snapshot,
)


class ReviewLookup(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    event_index = serializers.IntegerField(min_value=0, max_value=MAX_EVENT_INDEX, required=False)


class ReviewDecision(ReviewLookup):
    decision = serializers.ChoiceField(choices=("confirm", "reject"))
    verified = serializers.BooleanField()
    snapshot = serializers.RegexField(r"\A[0-9a-f]{64}\Z", trim_whitespace=False)

    def validate(self, attrs):
        fields = {"bot", "decision", "verified", "snapshot"}
        if attrs["decision"] == "confirm":
            fields.add("event_index")
        if set(self.initial_data) != fields or any(
            type(self.initial_data[key]) is not type(value) for key, value in attrs.items()
        ):
            raise serializers.ValidationError("请核对审核操作、机器人编号和凭证。")
        if self.initial_data["verified"] is not True:
            raise serializers.ValidationError("请明确确认本次审核。")
        return attrs


class ReceiptSerializer(serializers.Serializer):
    event_index = serializers.IntegerField()
    block_number = serializers.CharField()
    block_timestamp = serializers.DateTimeField(allow_null=True)
    currency = serializers.CharField()
    amount = AmountField(source="amount_sun")
    from_address = serializers.CharField()
    to_address = serializers.CharField()
    contract_address = serializers.CharField()
    snapshot = serializers.SerializerMethodField()

    def get_snapshot(self, event):
        return review_snapshot(self.context["order"], self.context["reviewer_id"], event)


@method_decorator(never_cache, name="dispatch")
class RechargeReviewView(APIView):
    backoffice_permissions = "commerce.review"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def check_permissions(self, request):
        super().check_permissions(request)
        if not can_review_commerce(request.user):
            raise PermissionDenied("当前账号没有审核充值的权限。")

    def handle_exception(self, exc):
        if isinstance(exc, RechargeError):
            status = {"permission_denied": 403, "storage_unavailable": 503}.get(exc.code, 409)
            return Response({"detail": str(exc)}, status=status)
        return super().handle_exception(exc)

    @staticmethod
    def _order(order_number, bot):
        order = generics.get_object_or_404(
            ShopRechargeRequest.objects.select_related("account__user"),
            order_number=order_number, account__bot_id=bot,
        )
        if order.is_automatic:
            raise RechargeError("自动充值订单不能人工审核。")
        return order

    def get(self, request, order_number):
        query = ReviewLookup(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        order = self._order(order_number, params["bot"])
        if order.status != ShopRechargeRequest.Status.PENDING:
            raise RechargeError("该申请已结束审核，请刷新进度。")
        receipts, historical_lookup = recharge_receipt_options(order, event_index=params.get("event_index"))
        context = {"order": order, "reviewer_id": request.user.pk}
        return Response({
            "order_number": order.order_number,
            "bot": order.account.bot_id,
            "telegram_bot_id": str(order.account.telegram_bot_id),
            "telegram_user_id": str(order.account.user.telegram_id),
            "tx_id": order.tx_id,
            "receiving_address": order.receiving_address,
            "snapshot": review_snapshot(order, request.user.pk),
            "historical_lookup": historical_lookup,
            "receipts": ReceiptSerializer(receipts, many=True, context=context).data,
        })

    def post(self, request, order_number):
        decision = ReviewDecision(data=request.data)
        decision.is_valid(raise_exception=True)
        data = decision.validated_data
        order = self._order(order_number, data["bot"])
        try:
            if data["decision"] == "confirm":
                reviewed = confirm_recharge(
                    order.pk, event_index=data["event_index"], reviewed_by=request.user,
                    verified=data["verified"], snapshot=data["snapshot"],
                )
            else:
                reviewed = reject_recharge(order.pk, reviewed_by=request.user, snapshot=data["snapshot"])
        except IntegrityError:
            return Response({"detail": "入账凭证冲突，请刷新进度后核对。"}, status=409)
        return Response({
            "order_number": reviewed.order_number, "bot": reviewed.account.bot_id,
            "status": reviewed.status, "reviewed_at": reviewed.reviewed_at,
        })
