"""根据链上事件生成当前订阅的 Redis 待发送提醒。"""

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.db import connection
from django.db.models import Exists, OuterRef, Q, QuerySet, Subquery
from django.utils import timezone

from botcore.models import BarkBinding, ModuleSwitch, TronAlert, TronNotification, TronSubscription, TronTransferEvent
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.block_transfers import valid_trc10_numbers
from botcore.tron.freeze_config import EXTERNAL_TYPES
from botcore.tron.redis_store import TronRedisTransaction, TronRedisUnavailable


FREEZE_ALERT_TYPES = (TronAlert.Type.USDT_FREEZE_PROPOSED, TronAlert.Type.USDT_FROZEN, *EXTERNAL_TYPES)


def notification_subscriptions() -> QuerySet[TronSubscription]:
    """在原订阅查询中只取本人在当前机器人下启用的绑定版本，扫描器不接触设备密钥。"""
    # Bark 默认开启且没有上级依赖。在同一条 SQL 内排除停用的绑定，Redis 重试期间无需再查询。
    bindings = BarkBinding.objects.filter(
        ~Exists(ModuleSwitch.objects.filter(key="bark", enabled=False)),
        bot_id=OuterRef("bot_id"), telegram_bot_id=OuterRef("telegram_bot_id"),
        user_id=OuterRef("user_id"), enabled=True,
    )
    return TronSubscription.objects.annotate(bark_version=Subquery(bindings.values("version")[:1]))


def _notice(
    subscription: TronSubscription, kind: str, source_id: int, observed_at: datetime, text: str,
) -> dict:
    notice = {
        "subscription_id": subscription.pk,
        "kind": kind,
        "source_id": source_id,
        "observed_at": observed_at.isoformat(),
        "text": text,
        "status": TronNotification.Status.PENDING,
        "attempts": 0,
        "next_attempt_at": timezone.now().isoformat(),
        "lease_id": None,
        "lease_until": None,
        "finished_at": None,
    }
    version = getattr(subscription, "bark_version", None)
    if version is not None:
        notice["bark_version"] = version.hex
    return notice


def load_block_subscriptions(
    transfer_address_ids: set[int], resource_address_ids: set[int],
) -> dict[str, list[TronSubscription]]:
    """在 Redis 事务前按地址主键分批读取本块涉及的转账和资源订阅。

    同一地址的两类订阅共用一次查询，按链上地址分组，各事件再核对对应模式的开始时间。
    空输入或无匹配时返回空字典。SQL 查询失败会向上传播，阻止本区块提交。
    """
    subscriptions_by_address: dict[str, list[TronSubscription]] = {}
    address_ids = sorted(transfer_address_ids | resource_address_ids)
    batch_size = connection.features.max_query_params or 1000
    if transfer_address_ids and resource_address_ids:
        # 同一地址可能同时出现在两个 IN 条件中。
        batch_size = max(1, batch_size // 2)
    for offset in range(0, len(address_ids), batch_size):
        batch = set(address_ids[offset:offset + batch_size])
        subscriptions = notification_subscriptions().filter(
            Q(address_id__in=batch & transfer_address_ids, transfer_started_at__isnull=False)
            | Q(address_id__in=batch & resource_address_ids, resource_started_at__isnull=False),
            address__enabled=True,
        ).select_related("address").only(
            "address__address", "transfer_started_at", "resource_started_at",
            "incoming_only", "trx_threshold_sun", "usdt_threshold_sun", "energy_threshold", "bandwidth_threshold",
        )
        for subscription in subscriptions:
            subscriptions_by_address.setdefault(subscription.address.address, []).append(subscription)
    return subscriptions_by_address


def transfer_direction(address: str, sender: str, recipient: str) -> str:
    if sender == recipient:
        return "自转账"
    return "收入" if address == recipient else "支出"


def transfer_matches(subscription: TronSubscription, direction: str, currency: str, amount_sun: int) -> bool:
    threshold = subscription.usdt_threshold_sun if currency == "USDT" else subscription.trx_threshold_sun
    return not (subscription.incoming_only and direction == "支出") and amount_sun >= threshold


def valid_daily_totals(totals: object) -> bool:
    return isinstance(totals, dict) and all(
        type(totals.get(field)) is int and totals[field] >= 0 for field in ("income_sun", "expense_sun")
    )


def _valid_daily_period(period: object, currency: str) -> bool:
    """只允许写入时生成的周期格式，避免误把损坏的记录当作新的一天。"""
    if not isinstance(period, dict) or period.keys() != {"day", "started_at", "contract"}:
        return False
    try:
        day = date.fromisoformat(period["day"])
        started = datetime.fromisoformat(period["started_at"])
    except (TypeError, ValueError):
        return False
    if day.isoformat() != period["day"] or timezone.is_naive(started) or started.isoformat() != period["started_at"]:
        return False
    contract = period["contract"]
    if currency == "TRX":
        return contract == ""
    return currency == "USDT" and isinstance(contract, str) and is_valid_tron_address(contract)


def _record_daily_totals(
    transaction: TronRedisTransaction, subscription: TronSubscription, event: TronTransferEvent, direction: str,
) -> dict[str, int]:
    """同一订阅每个币种只保留最近一个监测日，转账去重后与游标一并提交。"""
    key = f"{subscription.pk}:{event.currency}"
    period = {
        "day": timezone.localdate(event.block_timestamp).isoformat(),
        "started_at": subscription.transfer_started_at.isoformat(),
        "contract": event.contract_address,
    }
    previous = transaction.get("transfer_daily", key)
    if previous is not None and (
        not _valid_daily_period(previous.get("period"), event.currency)
        or not valid_daily_totals(previous.get("totals"))
    ):
        raise TronRedisUnavailable("TRON 转账日统计记录格式无效。")
    if previous and previous["period"] == period:
        totals = previous["totals"]
    else:
        totals = {"income_sun": 0, "expense_sun": 0}
    if direction != "自转账":
        field = "income_sun" if direction == "收入" else "expense_sun"
        totals[field] += event.amount_sun
        transaction.put("transfer_daily", key, {"period": period, "totals": totals})
    return totals


def build_transfer_notifications(
    transaction: TronRedisTransaction, event: TronTransferEvent,
    subscriptions_by_address: Mapping[str, Iterable[TronSubscription]],
) -> list[dict]:
    """仅对新入库的转账累计收支，再按订阅方向和阈值生成提醒。"""
    if event.block_timestamp is None:
        return []

    subscriptions = list(subscriptions_by_address.get(event.to_address, ()))
    if event.from_address != event.to_address:
        subscriptions.extend(subscriptions_by_address.get(event.from_address, ()))
    amount = Decimal(event.amount_sun).scaleb(-6).normalize()
    formatted_time = timezone.localtime(event.block_timestamp).strftime("%Y-%m-%d %H:%M:%S %z")
    notifications = []
    for subscription in subscriptions:
        if subscription.transfer_started_at is None or subscription.transfer_started_at >= event.block_timestamp:
            continue
        address = subscription.address.address
        direction = transfer_direction(address, event.from_address, event.to_address)
        totals = _record_daily_totals(transaction, subscription, event, direction)
        if not transfer_matches(subscription, direction, event.currency, event.amount_sun):
            continue
        # 保留旧版投递进程可直接发送的纯文本。核验过的余额在合并通知时单独入队。
        notice = _notice(
            subscription, TronNotification.Kind.TRANSFER, event.pk, event.block_timestamp, (
                f"TRON 转账提醒\n{direction} {amount:f} {event.currency}\n"
                f"监听地址：{address}\n付款地址：{event.from_address}\n收款地址：{event.to_address}\n"
                f"区块时间：{formatted_time}\n交易哈希：{event.tx_id}"
            ),
        )
        notifications.append({**notice, "daily_totals": totals})
    return notifications


def authorization_title(state: object, address: str) -> str | None:
    """仅凭有效的标准授权调用区分设置额度与清零，不把缺失额度当作取消。"""
    if not isinstance(state, dict) or state.get("owner_address") != address:
        return None
    for field in ("owner_address", "contract_address", "spender_address"):
        value = state.get(field)
        if not isinstance(value, str) or not is_valid_tron_address(value):
            return None
    amount = state.get("amount_raw")
    if not isinstance(amount, str) or len(amount) > 78 or not amount.isascii() or not amount.isdecimal():
        return None
    raw = int(amount)
    if raw >= 1 << 256 or str(raw) != amount:
        return None
    return "取消合约授权提醒" if raw == 0 else "合约授权提醒"


def trc10_direction(state: object, address: str) -> str | None:
    """入队和投递时都核对当前地址确为这笔 TRC10 转账的一端。"""
    if not isinstance(state, dict) or not valid_trc10_numbers(state.get("token_id"), state.get("amount_raw")):
        return None
    sender = state.get("from_address")
    recipient = state.get("to_address")
    if address not in (sender, recipient) or not all(
        isinstance(value, str) and is_valid_tron_address(value) for value in (sender, recipient)
    ):
        return None
    return transfer_direction(address, sender, recipient)


def freeze_subscribed(subscription: TronSubscription, observed_at: datetime) -> bool:
    """按事件时间检查任一有效的监听模式，同一地址订阅只通知一次。"""
    return any(
        started is not None and started < observed_at
        for started in (subscription.transfer_started_at, subscription.resource_started_at)
    )


def build_chain_notifications(
    alert_id: int, alert: Mapping[str, Any], subscriptions: Iterable[TronSubscription],
) -> list[dict]:
    """账户权限、合约授权和 TRC10 转账随资源监听生效，独立于转账和资源阈值。"""
    kind = alert["alert_type"]
    if kind in EXTERNAL_TYPES:
        observed = datetime.fromisoformat(alert["current_value"]["observed_at"])
        return [
            {
                **_notice(sub, TronNotification.Kind.RESOURCE, alert_id, observed, "USDT 冻结线索（未经链上核实）"),
                "alert_type": kind,
            }
            for sub in subscriptions if freeze_subscribed(sub, observed)
        ]
    observed_at = alert["block_timestamp"]
    if observed_at is None:
        return []
    address = alert["address_value"]
    if kind in FREEZE_ALERT_TYPES:
        state = alert["current_value"]
        heading = (
            "⚠️ USDT 冻结预警：多签已提交，尚未确认执行，提案可能不执行。"
            if kind == TronAlert.Type.USDT_FREEZE_PROPOSED else "🔴 USDT 冻结已执行：该笔交易已将地址加入黑名单。"
        )
        text = (
            f"{heading}\n监听地址：{address}\n提案编号：#{state['proposal_id']}\n"
            f"区块时间：{timezone.localtime(observed_at):%Y-%m-%d %H:%M:%S %z}\n交易哈希：{alert['tx_id']}"
        )
        return [
            {**_notice(sub, TronNotification.Kind.RESOURCE, alert_id, observed_at, text), "alert_type": kind}
            for sub in subscriptions if freeze_subscribed(sub, observed_at)
        ]
    if kind == TronAlert.Type.PERMISSION_CHANGED:
        title = "账户权限变动提醒"
    elif kind == TronAlert.Type.AUTHORIZATION_CHANGED:
        title = authorization_title(alert["current_value"], address)
        if title is None:
            return []
    elif kind == TronAlert.Type.TRC10_TRANSFER:
        direction = trc10_direction(alert["current_value"], address)
        if direction is None:
            return []
        title = f"TRC10 {direction}提醒"
    else:
        return []
    text = (
        f"TRON {title}\n监听地址：{address}\n"
        f"区块时间：{timezone.localtime(observed_at):%Y-%m-%d %H:%M:%S %z}\n交易哈希：{alert['tx_id']}"
    )
    notices = []
    for subscription in subscriptions:
        if subscription.resource_started_at is not None and subscription.resource_started_at < observed_at:
            notice = _notice(subscription, TronNotification.Kind.RESOURCE, alert_id, observed_at, text)
            notices.append({**notice, "alert_type": kind})
    return notices


RESOURCE_METRICS = {
    "energy_available": ("能量", "energy_threshold"),
    "bandwidth_available": ("带宽", "bandwidth_threshold"),
}


def resource_changes(previous: object, current: object) -> dict[str, tuple[int, int]]:
    """仅比较两次都已采集且有效的指标，缺失或错误值不能当作零。"""
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return {}
    changes = {}
    for field in RESOURCE_METRICS:
        before, after = previous.get(field), current.get(field)
        if type(before) is int and type(after) is int and min(before, after) >= 0 and before != after:
            changes[field] = (before, after)
    return changes


def build_resource_notifications(
    alert: TronAlert, subscriptions: Iterable[TronSubscription], *,
    previous_sampled_at: datetime | None, sampled_at: datetime,
) -> list[dict]:
    """仅推送两次有效采样之间达到订阅阈值的可用资源变化。"""
    if previous_sampled_at is None:
        return []

    changes = resource_changes(alert.previous_value, alert.current_value)
    if not changes:
        return []

    address = alert.address.address
    formatted_time = timezone.localtime(sampled_at).strftime("%Y-%m-%d %H:%M:%S %z")
    notifications = []
    for subscription in subscriptions:
        if subscription.resource_started_at is None or subscription.resource_started_at > previous_sampled_at:
            continue
        # 固定入队时实际命中的指标，避免等待发送期间修改阈值影响旧提醒。
        lines = {}
        for field, (before, after) in changes.items():
            label, threshold = RESOURCE_METRICS[field]
            if abs(after - before) >= getattr(subscription, threshold):
                lines[field] = f"可用{label}：{before} → {after}（{after - before:+d}）"
        if lines:
            text = "\n".join([
                "TRON 资源变动提醒", f"监听地址：{address}", *lines.values(), f"检查时间：{formatted_time}",
            ])
            notice = _notice(subscription, TronNotification.Kind.RESOURCE, alert.pk, sampled_at, text)
            notifications.append({**notice, "alert_type": alert.alert_type, "resource_fields": list(lines)})
    return notifications


def notice_index_keys(notice: dict) -> list[str]:
    """合并交易的每个原始来源都要有同一条通知的去重索引。"""
    parts = notice.get("tx_parts", [])
    if not isinstance(parts, list):
        return []
    keys = []
    for part in (notice, *parts):
        if not isinstance(part, dict) or part.get("kind") not in ("transfer", "resource"):
            return []
        sources = part.get("asset_event_ids", [part.get("source_id")])
        if not isinstance(sources, list) or not sources or sources[0] != part.get("source_id"):
            return []
        for pk in sources:
            if type(pk) is not int or pk <= 0:
                return []
            keys.append(f"{notice['subscription_id']}:{part['kind']}:{pk}")
    return keys


def queue_notifications(transaction, notices: list[dict]) -> int:
    """在调用方持有的 Redis 事务内去重并加入待发队列。"""
    count = 0
    for notice in notices:
        # 资源采样和链上告警共用 alerts 编号，同一订阅下可以沿用 resource 去重键。
        keys = notice_index_keys(notice)
        if not keys:
            raise TronRedisUnavailable("通知来源格式不正确，无法登记去重索引。")
        if any(transaction.get("notification_index", key) is not None for key in keys):
            continue
        identifier = transaction.next_id("notifications")
        record = {**notice, "id": identifier}
        version = record.pop("bark_version", None)
        transaction.put("notifications", identifier, record)
        if version is not None:
            # 同笔交易共用来源和去重索引，两个渠道分别持有租约与重试次数。
            transaction.put("bark_notifications", identifier, {
                "id": identifier, "version": version, "status": TronNotification.Status.PENDING,
                "next_attempt_at": record["next_attempt_at"], "attempts": 0, "lease_id": None, "lease_until": None,
            })
        for key in keys:
            transaction.put("notification_index", key, {"id": identifier})
        count += 1
    return count
