"""冻结提醒共用的余额快照、证据优先级和群组/个人通知。"""

from datetime import datetime, timedelta
from http.client import HTTPException
from time import monotonic

from django.db.models import Exists, OuterRef
from django.utils import timezone

from botcore.bot.freeze_groups import load_freeze_groups, queue_freeze_groups
from botcore.models import TronAddress, TronAlert, TronFreezeBroadcast
from botcore.tron.freeze_config import EXTERNAL_TYPES, PENDING, SENTINEL_RESULT, SENTINEL_WARNING
from botcore.tron.notification_events import build_chain_notifications, load_block_subscriptions, queue_notifications
from botcore.tron.redis_store import TronRedisTransaction
from botcore.tron.subscriptions import eligible_addresses


def freeze_addresses(targets: set[str]) -> dict[str, TronAddress]:
    """群组单独监听时仅扩大冻结事件的匹配范围，不收集额外转账流水。"""
    if not targets:
        return {}
    grouped = TronAddress.objects.filter(enabled=True).filter(
        Exists(TronFreezeBroadcast.objects.filter(address_id=OuterRef("pk"), address_value=OuterRef("address"))),
    )
    return (eligible_addresses() | grouped).in_bulk(sorted(targets), field_name="address")


def prepare_freeze_delivery(alerts: list[dict], provider):
    """余额是通知的附加信息，同一批按地址复用，读不到时照常预警。"""
    monitored = freeze_addresses({row["address_value"] for row in alerts})
    ids = {address.pk for address in monitored.values()}
    subscriptions = load_block_subscriptions(ids, ids)
    groups = load_freeze_groups(ids) if ids else {}
    read = getattr(provider, "get_freeze_balances", None)
    if callable(read):
        cache = {}
        deadline = monotonic() + 1
        for row in alerts:
            address = row["address_value"]
            if address not in monitored:
                continue
            if address not in cache and monotonic() < deadline:
                try:
                    raw = read(address, deadline=deadline)
                except (HTTPException, OSError, ValueError):
                    raw = {}
                values = {
                    f"{key.lower()}_sun": str(raw[key]) for key in ("TRX", "USDT")
                    if isinstance(raw, dict) and type(raw.get(key)) is int and 0 <= raw[key] < 2**256
                }
                if values:
                    values["sampled_at"] = timezone.now().isoformat()
                cache[address] = values
            if balances := cache.get(address):
                row["current_value"] = {**row["current_value"], "balances": balances}
    return monitored, subscriptions, groups


def _supersede(txn: TronRedisTransaction, previous: int, record: dict) -> None:
    older = txn.get("alerts", previous)
    if (
        older and older.get("address_value") == record["address_value"]
        and older.get("alert_type") in EXTERNAL_TYPES and not older.get("superseded_by")
    ):
        txn.put("alerts", previous, {**older, "superseded_by": record["id"]})


def track_evidence(txn: TronRedisTransaction, record: dict) -> None:
    """只取消弱来源待发任务。第三方消息无法覆盖链上提案和执行证据。"""
    address = record["address_value"]
    activity = txn.get("freeze_activity", address) or {}
    kind = record["alert_type"]
    observed = datetime.fromisoformat(record["block_timestamp"] or record["current_value"]["observed_at"])
    if kind not in EXTERNAL_TYPES:
        # 已知交易的提交回执优先于交易池，不能用时间差关联另一笔待打包提案。
        if record["current_value"].get("submission_tx_id") == record["tx_id"]:
            matched = txn.get("freeze_signal_index", f"pending:{record['tx_id'].lower()}:{record['event_index']}")
            if matched:
                _supersede(txn, matched["id"], record)
        previous = activity.get(kind)
        if not previous or datetime.fromisoformat(previous["time"]) <= observed:
            activity[kind] = {"time": observed.isoformat(), "id": record["id"]}
        weak = [SENTINEL_WARNING]
        if kind == TronAlert.Type.USDT_FROZEN:
            weak.append(SENTINEL_RESULT)
        for key in weak:
            item = activity.get(key)
            if item and observed >= datetime.fromisoformat(item["time"]) - timedelta(minutes=5):
                _supersede(txn, item["id"], record)
    else:
        # 群内没有提案号。仅对同地址短时间内重复或晚到的提示静默，不推断当前黑名单状态。
        stronger = [] if kind == PENDING else [TronAlert.Type.USDT_FROZEN, kind]
        if kind == SENTINEL_WARNING:
            stronger.extend([TronAlert.Type.USDT_FREEZE_PROPOSED, SENTINEL_RESULT, PENDING])
        for key in stronger:
            item = activity.get(key)
            if item and observed <= datetime.fromisoformat(item["time"]) + timedelta(minutes=5):
                record["superseded_by"] = item["id"]
                return
        if kind in (PENDING, SENTINEL_RESULT) and SENTINEL_WARNING in activity:
            _supersede(txn, activity[SENTINEL_WARNING]["id"], record)
        activity[kind] = {"time": observed.isoformat(), "id": record["id"]}
    txn.put("freeze_activity", address, activity)


def queue_freeze_delivery(txn: TronRedisTransaction, identifiers: list[int], subscriptions, groups) -> int:
    """整批完成后取最终状态，避免同块或同批中更早的预警再入队。"""
    rows = []
    notices = []
    for pk in identifiers:
        record = txn.get("alerts", pk)
        if record.get("resolved_by_tx_id") or record.get("superseded_by"):
            continue
        rows.append(record)
        source = record
        if record["block_timestamp"]:
            source = {**record, "block_timestamp": datetime.fromisoformat(record["block_timestamp"])}
        notices.extend(build_chain_notifications(pk, source, subscriptions.get(record["address_value"], ())))
    return queue_notifications(txn, notices) + queue_freeze_groups(txn, rows, groups)
