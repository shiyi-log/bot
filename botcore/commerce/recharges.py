"""商城收款地址、充值订单及升级前交易哈希申请的兼容处理。"""

import json
import secrets
from dataclasses import astuple, dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from botcore.api.operator_access import can_review_commerce
from botcore.commerce.models import OrderHandlingStatus
from botcore.db_fields import ExactCharField
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.block_transfers import TRON_TX_ID_PATTERN
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.redis_store import TronRedisStore, TronRedisUnavailable, get_tron_store
from botcore.tron.transaction_indexes import event_index_keys, normalized_tx_id

if TYPE_CHECKING:
    from botcore.commerce.services import ShopOwner
    from botcore.models import TronTransferEvent


# 商城入口复用链上交易哈希格式。
TX_ID_PATTERN = TRON_TX_ID_PATTERN
MAX_EVENT_INDEX = 2**31 - 1
MAX_PENDING_RECHARGES = 10


class RechargeError(ValueError):
    """可向用户或审核人员显示的充值错误。"""

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ObservedRechargeReceipt:
    """用于审核的只读事件，由交易哈希和合约索引确定。"""

    event_index: int
    block_number: int
    currency: str
    contract_address: str
    from_address: str
    to_address: str
    amount_sun: int
    sql_event_id: int | None = None
    block_timestamp: datetime | None = None

    @classmethod
    def from_sql(cls, event: "TronTransferEvent") -> "ObservedRechargeReceipt":
        return cls(
            event.event_index, event.block_number, event.currency, event.contract_address,
            event.from_address, event.to_address, event.amount_sun, event.pk, event.block_timestamp,
        )

    @classmethod
    def from_redis(cls, row: dict, tx_id: str) -> "ObservedRechargeReceipt":
        try:
            if (
                normalized_tx_id(row["tx_id"]) != tx_id
                or type(row["event_index"]) is not int or not 0 <= row["event_index"] <= MAX_EVENT_INDEX
                or type(row["block_number"]) is not int or row["block_number"] < 0
                or type(row["amount_sun"]) is not int or not 0 <= row["amount_sun"] <= 2**63 - 1
                or not all(isinstance(row[key], str) for key in (
                    "currency", "contract_address", "from_address", "to_address",
                ))
            ):
                raise ValueError
            stamp = row.get("block_timestamp")
            if stamp is not None:
                stamp = datetime.fromisoformat(stamp)
                if timezone.is_naive(stamp):
                    raise ValueError
            return cls(
                row["event_index"], row["block_number"], row["currency"], row["contract_address"],
                row["from_address"], row["to_address"], row["amount_sun"], block_timestamp=stamp,
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            raise RechargeError("扫块记录格式无效，暂时无法审核该事件。") from None


class ShopReceivingAddress(models.Model):
    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.PROTECT)
    telegram_bot_id = models.PositiveBigIntegerField()
    address = ExactCharField(max_length=34, unique=True)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bot", "telegram_bot_id"], name="unique_shop_receiving_identity"),
            models.CheckConstraint(condition=models.Q(telegram_bot_id__gt=0), name="valid_shop_receiving_identity"),
        ]

    def clean(self):
        if not isinstance(self.address, str) or not is_valid_tron_address(self.address):
            raise ValidationError({"address": "请输入有效的 TRON 主网地址。"})


def new_recharge_number() -> str:
    return "RC" + secrets.token_hex(10).upper()


def _legacy_recharge_state() -> models.Q:
    common = models.Q(
        requested_amount_sun__isnull=True, expected_amount_sun__isnull=True, expires_at__isnull=True,
        tx_id__isnull=False, credited_at__isnull=True, block_timestamp__isnull=True, block_number__isnull=True,
    )
    reviewed = models.Q(reviewed_by__isnull=False, reviewed_at__isnull=False)
    credit = models.Q(
        status="credited", currency__in=["TRX", "USDT"], amount_sun__isnull=False, amount_sun__gt=0,
    ) & reviewed & (
        models.Q(event__isnull=False, redis_event_index__isnull=True)
        | models.Q(event__isnull=True, redis_event_index__isnull=False)
    )
    unpaid = models.Q(event__isnull=True, redis_event_index__isnull=True, currency="", amount_sun__isnull=True)
    return common & (credit | (unpaid & (
        models.Q(status="pending", reviewed_by__isnull=True, reviewed_at__isnull=True)
        | (models.Q(status="rejected") & reviewed)
    )))


def _automatic_recharge_state() -> models.Q:
    common = models.Q(
        currency__in=["TRX", "USDT"], requested_amount_sun__isnull=False, requested_amount_sun__gt=0,
        expected_amount_sun__isnull=False, expected_amount_sun__gt=models.F("requested_amount_sun"),
        expires_at__isnull=False, expires_at__gt=models.F("created_at"),
        reviewed_by__isnull=True, reviewed_at__isnull=True, event__isnull=True,
    )
    unpaid = models.Q(
        status__in=["pending", "expired"], tx_id__isnull=True, amount_sun__isnull=True,
        redis_event_index__isnull=True, credited_at__isnull=True, block_timestamp__isnull=True, block_number__isnull=True,
    )
    credit = models.Q(
        status="credited", tx_id__isnull=False, redis_event_index__isnull=False, credited_at__isnull=False,
        amount_sun__isnull=False, amount_sun=models.F("expected_amount_sun"), block_timestamp__isnull=False,
        block_timestamp__gte=models.F("created_at"), block_timestamp__lt=models.F("expires_at"),
        block_number__isnull=False, block_number__gt=0,
    )
    return common & (unpaid | credit)


class ShopRechargeRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待审核"
        CREDITED = "credited", "已入账"
        REJECTED = "rejected", "已拒绝"
        EXPIRED = "expired", "已过期"

    account = models.ForeignKey("botcore.ShopAccount", on_delete=models.PROTECT, related_name="recharges")
    order_number = models.CharField(max_length=32, unique=True, default=new_recharge_number, editable=False)
    tx_id = models.CharField(max_length=64, db_index=True, null=True, blank=True)
    receiving_address = ExactCharField(max_length=34)
    event = models.OneToOneField("botcore.TronTransferEvent", null=True, blank=True, on_delete=models.PROTECT)
    redis_event_index = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    handling_status = models.CharField(
        max_length=10, choices=OrderHandlingStatus.choices, editable=False,
        default=OrderHandlingStatus.UNHANDLED, db_default=OrderHandlingStatus.UNHANDLED,
    )
    handling_version = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    currency = models.CharField(max_length=4, blank=True)
    requested_amount_sun = models.PositiveBigIntegerField(null=True, blank=True)
    expected_amount_sun = models.PositiveBigIntegerField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    block_timestamp = models.DateTimeField(null=True, blank=True)
    credited_at = models.DateTimeField(null=True, blank=True)
    amount_sun = models.PositiveBigIntegerField(null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_automatic(self) -> bool:
        return self.expected_amount_sun is not None

    @property
    def display_status(self) -> str:
        if self.is_automatic and self.status == self.Status.PENDING:
            return "已过期" if self.expires_at <= timezone.now() else "待到账"
        return self.get_status_display()

    class Meta:
        ordering = ["-pk"]
        indexes = [models.Index(fields=["status", "expires_at"], name="shop_recharge_expiry")]
        constraints = [
            models.UniqueConstraint(fields=["account", "tx_id"], name="unique_shop_recharge_account_tx"),
            models.CheckConstraint(
                condition=models.Q(handling_status__in=OrderHandlingStatus.values), name="valid_shop_recharge_handling",
            ),
            models.UniqueConstraint(fields=["tx_id", "redis_event_index"], name="unique_shop_recharge_redis_event"),
            models.UniqueConstraint(
                fields=["receiving_address", "currency", "expected_amount_sun"], name="unique_shop_recharge_amount",
            ),
            models.CheckConstraint(
                condition=_legacy_recharge_state() | _automatic_recharge_state(), name="valid_shop_recharge_state",
            ),
        ]


def recharge_history(owner: "ShopOwner") -> models.QuerySet[ShopRechargeRequest]:
    """按提交顺序倒序读取本人的全部充值申请，保留旧地址的历史记录。"""
    return ShopRechargeRequest.objects.filter(**owner.related_account_scope).order_by("-pk")


def list_recharges(
    owner: "ShopOwner", *, limit: int = 10, offset: int = 0,
) -> models.QuerySet[ShopRechargeRequest]:
    return recharge_history(owner)[offset:offset + limit]


def get_receiving_address(owner: "ShopOwner", *, lock: bool = False) -> str | None:
    """返回此机器人身份当前开放的收款地址。"""
    addresses = ShopReceivingAddress.objects.filter(
        bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id, enabled=True,
    )
    if lock:
        addresses = addresses.select_for_update()
    address = addresses.values_list("address", flat=True).first()
    return address if address is not None and is_valid_tron_address(address) else None


def submit_recharge(
    owner: "ShopOwner", *, tx_id: str, expected_address: str | None = None,
) -> ShopRechargeRequest:
    from botcore.commerce.services import get_shop_account

    tx_id = normalized_tx_id(tx_id.strip()) if isinstance(tx_id, str) else None
    if not tx_id:
        raise RechargeError("请输入 64 位十六进制交易哈希。")
    with transaction.atomic():
        account = get_shop_account(owner, lock=True)
        existing = account.recharges.filter(tx_id=tx_id).first()
        if existing is not None:
            return existing
        # 旧申请沿用提交时的地址，新申请锁定收款配置，避免核对后、登记前被换址。
        receiving_address = get_receiving_address(owner, lock=True)
        if receiving_address is None:
            raise RechargeError("当前机器人尚未开放充值审核，请联系管理员。", code="address_unavailable")
        if expected_address is not None and expected_address != receiving_address:
            raise RechargeError("收款地址已变更，请重新核对。已转账请联系管理员。", code="address_changed")
        if account.recharges.filter(status=ShopRechargeRequest.Status.PENDING).count() >= MAX_PENDING_RECHARGES:
            raise RechargeError("待审核申请已达上限，请等现有申请处理完成。")
        return account.recharges.create(tx_id=tx_id, receiving_address=receiving_address)


def review_snapshot(
    recharge: ShopRechargeRequest, reviewer_id: int, event: ObservedRechargeReceipt | None = None,
) -> str:
    """把本次核对的用户、交易和可选凭证绑定到审核员，避免提交时依据已变化。"""
    account = recharge.account
    snapshot = [
        reviewer_id, recharge.pk, recharge.order_number, recharge.tx_id, recharge.receiving_address,
        account.pk, account.bot_id, account.telegram_bot_id, account.user.telegram_id,
        astuple(event) if event else None,
    ]
    return salted_hmac("botcore.shop.review", json.dumps(snapshot, default=str), algorithm="sha256").hexdigest()


def _review_target(recharge_id: int, reviewed_by) -> ShopRechargeRequest:
    requests = ShopRechargeRequest.objects.filter(pk=recharge_id)
    reserve_sqlite_write(requests.filter(pk__isnull=True), "status")
    # 审核事务锁住当前审核员、组成员关系及所用角色标记至交易提交。
    reviewer = get_user_model().objects.select_for_update().filter(pk=reviewed_by.pk, is_active=True).first()
    if reviewer is None or not can_review_commerce(reviewer, lock=True):
        raise RechargeError("只有启用的员工超级管理员或商城审核员可以审核充值。", code="permission_denied")
    recharge = requests.select_for_update().first()
    if recharge is None:
        raise RechargeError("充值申请不存在。")
    if recharge.is_automatic:
        raise RechargeError("自动充值订单由固化交易确认，不能人工审核。")
    return recharge


def _receiving_event(recharge: ShopRechargeRequest, event: ObservedRechargeReceipt) -> bool:
    from botcore.commerce.chain_receipts import is_shop_receipt

    return event.to_address == recharge.receiving_address and is_shop_receipt(
        event.currency, event.contract_address, event.amount_sun, event.from_address, event.to_address,
    )


def _redis_receipt(store: TronRedisStore, identifier: int, tx_id: str) -> ObservedRechargeReceipt:
    if type(identifier) is not int or identifier <= 0:
        raise RechargeError("扫块事件索引格式无效，暂时无法审核该事件。")
    row = store.get("events", identifier)
    if row is None:
        raise RechargeError("扫块事件索引缺少对应记录，暂时无法审核该事件。")
    receipt = ObservedRechargeReceipt.from_redis(row, tx_id)
    if "id" in row and (type(row["id"]) is not int or row["id"] != identifier):
        raise RechargeError("扫块事件记录与索引不符，暂时无法审核该事件。")
    for key in event_index_keys(row["tx_id"], receipt.event_index):
        entry = store.get("event_index", key)
        if entry is not None and (type(entry.get("id")) is not int or entry["id"] != identifier):
            raise RechargeError("未找到唯一的扫块事件，请核对哈希和事件索引。")
    return receipt


def _redis_receipts_for_tx(store: TronRedisStore, tx_id: str) -> list[ObservedRechargeReceipt] | None:
    indexed = store.get("events_by_tx", tx_id)
    if indexed is None:
        return None
    identifiers = indexed.get("event_ids")
    if not isinstance(identifiers, list) or not identifiers:
        raise RechargeError("扫块事件索引格式无效，暂时无法审核该交易。")
    events = [_redis_receipt(store, identifier, tx_id) for identifier in identifiers]
    if len({event.event_index for event in events}) != len(events):
        raise RechargeError("未找到唯一的扫块事件，请核对哈希和事件索引。")
    return events


def recharge_receipt_options(
    recharge: ShopRechargeRequest, *, event_index: int | None = None,
) -> tuple[list[ObservedRechargeReceipt], bool]:
    """列出指定交易的可审核事件；缺少新索引时允许按历史合约索引查找。"""
    from botcore.models import TronTransferEvent

    historical_lookup = False
    if settings.TRON_REDIS_URL:
        try:
            store = get_tron_store()
            candidates = _redis_receipts_for_tx(store, recharge.tx_id)
            if candidates is None:
                historical_lookup = True
                candidates = [] if event_index is None else [_resolve_receipt(recharge, event_index)]
        except TronRedisUnavailable:
            raise RechargeError("TRON 事件存储暂时不可用，请稍后审核。", code="storage_unavailable") from None
    else:
        candidates = [
            ObservedRechargeReceipt.from_sql(event)
            for event in TronTransferEvent.objects.alias(normalized_tx_id=Lower("tx_id")).filter(
                normalized_tx_id=recharge.tx_id, to_address=recharge.receiving_address,
            )
        ]
    if event_index is not None:
        candidates = [event for event in candidates if event.event_index == event_index]
    return sorted(
        (event for event in candidates if _receiving_event(recharge, event)),
        key=lambda event: event.event_index,
    ), historical_lookup


def _resolve_receipt(recharge: ShopRechargeRequest, event_index: int) -> ObservedRechargeReceipt:
    from botcore.models import TronTransferEvent

    if settings.TRON_REDIS_URL:
        try:
            store = get_tron_store()
            events = _redis_receipts_for_tx(store, recharge.tx_id)
            if events is not None:
                candidates = [event for event in events if event.event_index == event_index]
            else:
                # 旧版 Redis 尚无交易索引，可以通过原去重键定点读取。
                identifiers = set()
                for key in event_index_keys(recharge.tx_id, event_index):
                    matching = store.get("event_index", key)
                    if matching is not None:
                        identifier = matching.get("id")
                        if type(identifier) is not int:
                            raise RechargeError("扫块事件索引格式无效，暂时无法审核该事件。")
                        identifiers.add(identifier)
                candidates = [_redis_receipt(store, identifier, recharge.tx_id) for identifier in identifiers]
                if any(event.event_index != event_index for event in candidates):
                    raise RechargeError("扫块事件索引格式无效，暂时无法审核该事件。")
        except TronRedisUnavailable:
            raise RechargeError("TRON 事件存储暂时不可用，请稍后审核。", code="storage_unavailable") from None
    else:
        candidates = [
            ObservedRechargeReceipt.from_sql(event)
            for event in TronTransferEvent.objects.select_for_update().alias(normalized_tx_id=Lower("tx_id")).filter(
                normalized_tx_id=recharge.tx_id, event_index=event_index,
            ).order_by("pk")[:2]
        ]
    if len(candidates) != 1:
        raise RechargeError("未找到唯一的扫块事件，请核对哈希和事件索引。")
    return candidates[0]


@transaction.atomic
def confirm_recharge(
    recharge_id: int, *, event_index: int, reviewed_by, verified: bool, snapshot: str | None = None,
) -> ShopRechargeRequest:
    from botcore.commerce.services import ShopError, ShopOwner, credit_balance

    if verified is not True:
        raise RechargeError("请先核验链上实际到账及申请人归属。")
    if type(event_index) is not int or not 0 <= event_index <= MAX_EVENT_INDEX:
        raise RechargeError("转账事件索引无效。")
    recharge = _review_target(recharge_id, reviewed_by)
    if recharge.status == ShopRechargeRequest.Status.CREDITED:
        credited_index = recharge.redis_event_index if recharge.event_id is None else recharge.event.event_index
        if credited_index == event_index:
            return recharge
        raise RechargeError("该申请已使用其他转账事件入账。")
    if recharge.status != ShopRechargeRequest.Status.PENDING:
        raise RechargeError("该申请已结束审核。")

    event = _resolve_receipt(recharge, event_index)
    if not _receiving_event(recharge, event):
        raise RechargeError("扫块事件的收款地址、来源、币种或金额无法匹配。")
    if snapshot is not None and not constant_time_compare(snapshot, review_snapshot(recharge, reviewed_by.pk, event)):
        raise RechargeError("申请或扫块凭证已变化，请刷新后重新核验。")
    automatic = ShopRechargeRequest.objects.filter(
        receiving_address=event.to_address, currency=event.currency, expected_amount_sun=event.amount_sun,
    )
    if event.block_timestamp is not None:
        automatic = automatic.filter(created_at__lte=event.block_timestamp, expires_at__gt=event.block_timestamp)
    if automatic.exists():
        raise RechargeError("该金额已分配给自动充值订单，不能用于旧申请。")
    if ShopRechargeRequest.objects.alias(prior_tx_id=Lower("event__tx_id")).filter(
        models.Q(tx_id=recharge.tx_id, redis_event_index=event_index)
        | models.Q(prior_tx_id=recharge.tx_id, event__event_index=event_index),
    ).exists():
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
    recharge.event_id = event.sql_event_id
    recharge.redis_event_index = event_index if event.sql_event_id is None else None
    recharge.currency = event.currency
    recharge.amount_sun = event.amount_sun
    recharge.status = ShopRechargeRequest.Status.CREDITED
    recharge.reviewed_by = reviewed_by
    recharge.reviewed_at = timezone.now()
    recharge.save(update_fields=[
        "event", "redis_event_index", "currency", "amount_sun", "status", "reviewed_by", "reviewed_at",
    ])
    return recharge


@transaction.atomic
def reject_recharge(recharge_id: int, *, reviewed_by, snapshot: str | None = None) -> ShopRechargeRequest:
    recharge = _review_target(recharge_id, reviewed_by)
    if recharge.status == ShopRechargeRequest.Status.REJECTED:
        return recharge
    if recharge.status != ShopRechargeRequest.Status.PENDING:
        raise RechargeError("已入账的申请无法拒绝。")
    if snapshot is not None and not constant_time_compare(snapshot, review_snapshot(recharge, reviewed_by.pk)):
        raise RechargeError("申请已变化，请刷新后重新核验。")
    recharge.status = ShopRechargeRequest.Status.REJECTED
    recharge.reviewed_by = reviewed_by
    recharge.reviewed_at = timezone.now()
    recharge.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    return recharge
