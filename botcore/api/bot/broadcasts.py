"""后台消息群发。只返回批次和汇总，不提供收件人列表。"""

from django.db.models import Count, Q
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from botcore.bot.broadcasts import BroadcastConflict, cancel_broadcast, enqueue_broadcast, preview_broadcast
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER
from botcore.models import BroadcastDelivery, TelegramBot, TelegramBroadcast


class BroadcastTarget(serializers.Serializer):
    bot = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) != self.fields.keys() or type(data.get("bot")) is not int:
            raise serializers.ValidationError({"detail": "请选择机器人并仅提交本次操作需要的字段。"})
        return super().to_internal_value(data)


class BroadcastPreview(BroadcastTarget):
    text = serializers.CharField(max_length=4096, trim_whitespace=False)

    def validate_text(self, value):
        if not isinstance(self.initial_data["text"], str) or not value.strip():
            raise serializers.ValidationError("请输入非空的消息正文。")
        return value


class BroadcastInput(BroadcastPreview):
    confirmation = serializers.CharField(max_length=2048, trim_whitespace=False)


class BroadcastSummary(serializers.ModelSerializer):
    bot_name = serializers.CharField(source="bot.name")
    telegram_bot_id = serializers.CharField()
    total = serializers.IntegerField()
    pending = serializers.IntegerField()
    sending = serializers.IntegerField()
    sent = serializers.IntegerField()
    failed = serializers.IntegerField()
    unknown = serializers.IntegerField()
    cancelled = serializers.IntegerField()

    class Meta:
        model = TelegramBroadcast
        fields = (
            "request_id", "bot", "bot_name", "telegram_bot_id", "text", "created_at", "cancelled_at", "retry_at",
            "total", "pending", "sending", "sent", "failed", "unknown", "cancelled",
        )


def _summaries():
    return TelegramBroadcast.objects.select_related("bot").defer("bot__token_ciphertext").annotate(
        total=Count("deliveries"),
        **{
            status: Count("deliveries", filter=Q(deliveries__status=status))
            for status in BroadcastDelivery.Status.values
        },
    ).order_by("-id")


@method_decorator(never_cache, name="dispatch")
class BroadcastViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    backoffice_permissions = "broadcasts.manage"
    serializer_class = BroadcastSummary
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    filter_backends = []
    lookup_field = "request_id"
    lookup_value_regex = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

    def get_queryset(self):
        params = self.request.query_params
        if len(params.getlist("bot")) != 1:
            raise serializers.ValidationError({"detail": "请选择一台机器人。"})
        field = serializers.IntegerField(min_value=1, max_value=MAX_TELEGRAM_IDENTIFIER)
        return _summaries().filter(bot_id=field.run_validation(params["bot"]))

    def handle_exception(self, exc):
        if isinstance(exc, BroadcastConflict):
            return Response({"detail": str(exc)}, status=409)
        if isinstance(exc, (TelegramBot.DoesNotExist, TelegramBroadcast.DoesNotExist)):
            exc = NotFound("机器人或群发记录不存在。")
        return super().handle_exception(exc)

    def _input(self, serializer):
        data = serializer(data=self.request.data)
        data.is_valid(raise_exception=True)
        return {**data.validated_data, "operator_id": self.request.user.pk}

    @action(detail=False, methods=["post"])
    def preview(self, request):
        return Response(preview_broadcast(**self._input(BroadcastPreview)))

    def create(self, request):
        job, created = enqueue_broadcast(**self._input(BroadcastInput))
        return Response(self.get_serializer(_summaries().get(pk=job.pk)).data, status=201 if created else 200)

    @action(detail=True, methods=["post"])
    def cancel(self, request, request_id):
        job = cancel_broadcast(request_id=request_id, **self._input(BroadcastTarget))
        return Response(self.get_serializer(_summaries().get(pk=job.pk)).data)
