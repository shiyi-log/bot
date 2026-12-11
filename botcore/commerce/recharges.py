"""复用扫块观测，人工核对到账后为商城账户记账。"""

import re
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.persistence import reserve_sqlite_write

if TYPE_CHECKING:
    from botcore.commerce.services import ShopOwner


TX_ID_PATTERN = re.compile(r"[0-9A-Fa-f]{64}", re.ASCII)
MAX_EVENT_INDEX = 2**31 - 1
MAX_PENDING_RECHARGES = 10


class RechargeError(ValueError):
    """可向用户或审核人员显示的充值错误。"""


class ShopReceivingAddress(models.Model):
    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.PROTECT)
    telegram_bot_id = models.PositiveBigIntegerField()
    address = models.CharField(max_length=34, unique=True)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bot", "telegram_bot_id"], name="unique_shop_receiving_identity"),
            models.CheckConstraint(condition=models.Q(telegram_bot_id__gt=0), name="valid_shop_receiving_identity"),
        ]

    def clean(self):
        from botcore.models import TronAddress

        if not is_valid_tron_address(self.address):
            raise ValidationError({"address": "请输入有效的 TRON 主网地址。"})
        if self.enabled and not TronAddress.objects.filter(
            address=self.address, admin_managed=True, enabled=True,
        ).exists():
            raise ValidationError({"address": "请先在运行后台添加并启用该监控地址。"})


class ShopRechargeRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待审核"
        CREDITED = "credited", "已入账"
        REJECTED = "rejected", "已拒绝"

    account = models.ForeignKey("botcore.ShopAccount", on_delete=models.PROTECT, related_name="recharges")
    tx_id = models.CharField(max_length=64, db_index=True)
    receiving_address = models.CharField(max_length=34)
    event = models.OneToOneField("botcore.TronTransferEvent", null=True, blank=True, on_delete=models.PROTECT)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    currency = models.CharField(max_length=4, blank=True)
    amount_sun = models.PositiveBigIntegerField(null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["account", "tx_id"], name="unique_shop_recharge_account_tx"),
            models.CheckConstraint(
                condition=(
                    models.Q(status="credited", event__isnull=False, currency__in=["TRX", "USDT"],
                             amount_sun__isnull=False, amount_sun__gt=0,
                             reviewed_by__isnull=False, reviewed_at__isnull=False)
                    | models.Q(status="pending", event__isnull=True, currency="", amount_sun__isnull=True,
                               reviewed_by__isnull=True, reviewed_at__isnull=True)
                    | models.Q(status="rejected", event__isnull=True, currency="", amount_sun__isnull=True,
                               reviewed_by__isnull=False, reviewed_at__isnull=False)
                ),
                name="valid_shop_recharge_review",
            ),
        ]


def list_recharges(owner: "ShopOwner", *, limit: int = 10, offset: int = 0):
    """读取当前私聊用户的充值记录。"""
    return ShopRechargeRequest.objects.filter(
        account__bot_id=owner.bot_id,
        account__telegram_bot_id=owner.telegram_bot_id,
        account__user__telegram_id=owner.telegram_user_id,
    )[offset:offset + limit]


def get_receiving_address(owner: "ShopOwner") -> str | None:
    """返回此机器人身份当前开放的收款地址。"""
    from botcore.models import TronAddress

    monitored_addresses = TronAddress.objects.filter(admin_managed=True, enabled=True).values("address")
    return ShopReceivingAddress.objects.filter(
        bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id,
        enabled=True, address__in=monitored_addresses,
    ).values_list("address", flat=True).first()


def submit_recharge(owner: "ShopOwner", *, tx_id: str) -> ShopRechargeRequest:
    from botcore.commerce.services import get_shop_account

    if not isinstance(tx_id, str) or not TX_ID_PATTERN.fullmatch(tx_id.strip()):
        raise RechargeError("请输入 64 位十六进制交易哈希。")
    tx_id = tx_id.strip().lower()
    with transaction.atomic():
        account = get_shop_account(owner, lock=True)
        existing = account.recharges.filter(tx_id=tx_id).first()
        if existing is not None:
            return existing
        receiving_address = get_receiving_address(owner)
        if receiving_address is None:
            raise RechargeError("当前机器人尚未开放充值审核，请联系管理员。")
        if account.recharges.filter(status=ShopRechargeRequest.Status.PENDING).count() >= MAX_PENDING_RECHARGES:
            raise RechargeError("待审核申请已达上限，请等现有申请处理完成。")
        return account.recharges.create(tx_id=tx_id, receiving_address=receiving_address)


def _review_target(recharge_id: int, reviewed_by) -> ShopRechargeRequest:
    if not (reviewed_by.is_active and reviewed_by.is_superuser and reviewed_by.pk is not None):
        raise RechargeError("只有启用的超级管理员可以审核充值。")
    requests = ShopRechargeRequest.objects.filter(pk=recharge_id)
    reserve_sqlite_write(requests, "status")
    recharge = requests.select_for_update().first()
    if recharge is None:
        raise RechargeError("充值申请不存在。")
    return recharge


@transaction.atomic
def confirm_recharge(recharge_id: int, *, event_index: int, reviewed_by, verified: bool) -> ShopRechargeRequest:
    from botcore.commerce.services import ShopError, ShopOwner, credit_balance
    from botcore.models import TronTransferEvent
    from botcore.tron.providers import DEFAULT_USDT_CONTRACT

    if verified is not True:
        raise RechargeError("请先核验链上实际到账及申请人归属。")
    if type(event_index) is not int or not 0 <= event_index <= MAX_EVENT_INDEX:
        raise RechargeError("转账事件索引无效。")
    recharge = _review_target(recharge_id, reviewed_by)
    if recharge.status == ShopRechargeRequest.Status.CREDITED:
        if recharge.event.event_index == event_index:
            return recharge
        raise RechargeError("该申请已使用其他转账事件入账。")
    if recharge.status != ShopRechargeRequest.Status.PENDING:
        raise RechargeError("该申请已结束审核。")

    candidates = list(TronTransferEvent.objects.select_for_update().filter(
        tx_id__iexact=recharge.tx_id, event_index=event_index,
    ).order_by("pk")[:2])
    if len(candidates) != 1:
        raise RechargeError("未找到唯一的扫块事件，请核对哈希和事件索引。")
    event = candidates[0]
    if (
        event.to_address != recharge.receiving_address or event.from_address == event.to_address
        or event.amount_sun <= 0
        or (event.currency, event.contract_address) not in {("TRX", ""), ("USDT", DEFAULT_USDT_CONTRACT)}
    ):
        raise RechargeError("扫块事件的收款地址、来源、币种或金额无法匹配。")
    if ShopRechargeRequest.objects.filter(event=event).exists():
        raise RechargeError("该转账事件已用于入账。")

    account = recharge.account
    owner = ShopOwner(account.bot_id, account.telegram_bot_id, account.user.telegram_id)
    try:
        credit_balance(
            owner, currency=event.currency, amount_sun=event.amount_sun,
            reference=f"tron:{recharge.tx_id}:{event.event_index}",
        )
    except ShopError as error:
        raise RechargeError(str(error)) from error
    recharge.event = event
    recharge.currency = event.currency
    recharge.amount_sun = event.amount_sun
    recharge.status = ShopRechargeRequest.Status.CREDITED
    recharge.reviewed_by = reviewed_by
    recharge.reviewed_at = timezone.now()
    recharge.save(update_fields=["event", "currency", "amount_sun", "status", "reviewed_by", "reviewed_at"])
    return recharge


@transaction.atomic
def reject_recharge(recharge_id: int, *, reviewed_by) -> ShopRechargeRequest:
    recharge = _review_target(recharge_id, reviewed_by)
    if recharge.status == ShopRechargeRequest.Status.REJECTED:
        return recharge
    if recharge.status != ShopRechargeRequest.Status.PENDING:
        raise RechargeError("已入账的申请无法拒绝。")
    recharge.status = ShopRechargeRequest.Status.REJECTED
    recharge.reviewed_by = reviewed_by
    recharge.reviewed_at = timezone.now()
    recharge.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    return recharge
