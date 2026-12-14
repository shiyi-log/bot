"""商城入账通知与余额流水共同提交，独立于地址订阅和客服消息。"""

from typing import TYPE_CHECKING

from django.db import models
from django.utils import timezone

if TYPE_CHECKING:
    from botcore.commerce.recharges import ShopRechargeRequest


class ShopRechargeNotification(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待发送"
        SENDING = "sending", "发送中"
        SENT = "sent", "已发送"

    recharge = models.OneToOneField(
        "botcore.ShopRechargeRequest", on_delete=models.PROTECT, related_name="notification",
    )
    # 重试时仍展示本次入账后的余额，避免混入后续消费或另一笔充值。
    balance_sun = models.PositiveBigIntegerField()
    status = models.CharField(max_length=7, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    # 发送中时为本次租约的失效时间，进程中断后到期即可重新领取。
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_id = models.UUIDField(null=True, blank=True)
    last_error = models.CharField(max_length=80, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="shop_recharge_notice_due"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(status="pending", lease_id__isnull=True, sent_at__isnull=True)
                    | models.Q(status="sending", lease_id__isnull=False, sent_at__isnull=True)
                    | models.Q(status="sent", lease_id__isnull=True, sent_at__isnull=False)
                ),
                name="valid_shop_recharge_notice",
            ),
        ]


def enqueue_recharge_notification(
    recharge: "ShopRechargeRequest", *, balance_sun: int,
) -> ShopRechargeNotification:
    """由入账事务调用。重复提交同一订单时保留首笔快照和发送进度。"""
    if not recharge.is_automatic or recharge.status != recharge.Status.CREDITED:
        raise ValueError("只能为已自动入账的充值单生成通知。")
    notification, _ = ShopRechargeNotification.objects.get_or_create(
        recharge=recharge, defaults={"balance_sun": balance_sun},
    )
    return notification
