"""清理已结束的通知和已过期的机器人退避记录。"""

from collections.abc import Callable
from datetime import datetime
from itertools import islice

from botcore.models import TronNotification
from botcore.tron.notification_events import notice_index_keys
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction


_BATCH_SIZE = 100
_FINISHED_STATUSES = (
    TronNotification.Status.SENT, TronNotification.Status.FAILED, TronNotification.Status.CANCELLED,
)


def _read_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.utcoffset() is not None else None


def _has_dedupe_entry(txn: TronRedisTransaction, record: dict) -> bool:
    subscription_id = record.get("subscription_id")
    source_id = record.get("source_id")
    kind = record.get("kind")
    if (
        type(subscription_id) is not int or subscription_id <= 0
        or type(source_id) is not int or source_id <= 0
        or kind not in (TronNotification.Kind.TRANSFER, TronNotification.Kind.RESOURCE)
    ):
        return False
    keys = notice_index_keys(record)
    if not keys:
        return False
    for key in keys:
        entry = txn.get("notification_index", key)
        if entry is None or type(entry.get("id")) is not int or entry["id"] != record["id"]:
            return False
    return True


def _prune_collection(
    store: TronRedisStore, collection: str, expired: Callable[[str, dict], bool],
) -> int:
    def prune_batch(txn: TronRedisTransaction, fields: list[str]) -> int:
        removed = 0
        for field in fields:
            record = txn.get(collection, field)
            if record is None or not expired(field, record):
                continue
            if collection == "notifications" and not _has_dedupe_entry(txn, record):
                continue
            if collection == "notifications" and txn.get("bark_notifications", field):
                # Bark 任务引用同编号的原文，清理来源时一并清除过期任务和到期索引。
                txn.delete("bark_notifications", field)
            txn.delete(collection, field)
            removed += 1
        return removed

    candidates = (
        field for field, record in store.scan_records(collection, count=_BATCH_SIZE)
        if expired(field, record)
    )
    removed = 0
    # 在进入 WATCH 前筛选候选项，每批事务复核最新状态后才删除。
    while fields := list(islice(candidates, _BATCH_SIZE)):
        removed += store.atomic(lambda txn: prune_batch(txn, fields))
    return removed


def prune_tron_notifications(
    store: TronRedisStore, *, finished_before: datetime, now: datetime,
) -> tuple[int, int]:
    """分批清理通知历史和过期退避，保留防止重放的通知索引。"""
    def old_notice(field: str, record: dict) -> bool:
        identifier = record.get("id")
        if (
            type(identifier) is not int or identifier <= 0 or str(identifier) != field
            or record.get("status") not in _FINISHED_STATUSES
            or record.get("lease_id") is not None or record.get("lease_until") is not None
        ):
            return False
        finished = _read_timestamp(record.get("finished_at"))
        return finished is not None and finished < finished_before

    def expired_backoff(field: str, record: dict) -> bool:
        if not field.isascii() or not field.isdecimal() or field.startswith("0"):
            return False
        retry_at = _read_timestamp(record.get("retry_at"))
        return retry_at is not None and retry_at <= now

    return (
        _prune_collection(store, "notifications", old_notice),
        _prune_collection(store, "notification_bot_retry", expired_backoff),
    )
