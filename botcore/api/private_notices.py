"""后台仅提供跨账号的投递统计，不提供私聊内容或代替用户授权的接口。"""

from datetime import timedelta

from django.db.models import Count, Exists, F, Max, OuterRef, Q
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.private_notices.delivery import RETENTION
from botcore.private_notices.models import NoticeChannel, NoticePreference, PrivateConnection, PrivateDelivery
from botcore.private_notices.providers import bark_network_enabled, bark_worker_enabled, network_enabled


@method_decorator(never_cache, name="dispatch")
class PrivateNoticeOverview(APIView):
    backoffice_permissions = "settings.manage"

    def get(self, request):
        active = PrivateConnection.objects.filter(active=True, bot__enabled=True, telegram_bot_id=F("bot__telegram_id"))
        muted = NoticePreference.objects.filter(
            bot_id=OuterRef("bot_id"), telegram_bot_id=OuterRef("telegram_bot_id"),
            owner_id=OuterRef("owner_id"), rules__private="off",
        )
        channels = NoticeChannel.objects.filter(connection__in=active.filter(~Exists(muted)), enabled=True)
        enabled = dict(channels.values_list("channel").annotate(count=Count("pk")))
        now = timezone.now()
        day = now - timedelta(days=1)
        deliveries = PrivateDelivery.objects.filter(Q(status="pending") | Q(finished_at__gte=now - RETENTION))
        counts = deliveries.values("route__channel").annotate(
            pending=Count("id", filter=Q(status="pending")),
            sent=Count("id", filter=Q(status="sent", finished_at__gte=day)),
            failed=Count("id", filter=Q(status="failed", finished_at__gte=day)),
            last=Max("finished_at", filter=Q(status="sent")),
        )
        stats = {row["route__channel"]: row for row in counts}
        rows = []
        for channel in NoticeChannel.Channel.values:
            row = stats.get(channel, {})
            rows.append({
                "channel": channel, "enabled": enabled.get(channel, 0), "pending": row.get("pending", 0),
                "sent_24h": row.get("sent", 0), "failed_24h": row.get("failed", 0),
            })
        return Response({
            "network_enabled": network_enabled(),
            "bark_network_enabled": bark_network_enabled(),
            "bark_worker_enabled": bark_worker_enabled(),
            "connections": active.count(),
            "subscribers": channels.values("connection_id").distinct().count(),
            "channels": rows,
            "last_delivery_at": max((row["last"] for row in stats.values() if row["last"]), default=None),
        })
