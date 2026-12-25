"""按 Telegram 身份保留 TRONSentinel 限流期限，避免监督器重启时提前访问。"""

import json
import logging
import re
from datetime import datetime, timedelta

from django.db import DatabaseError, transaction
from django.utils import timezone

from botcore.models import TronFreezeSettings
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.redis_store import TronRedisTransaction, TronRedisUnavailable


logger = logging.getLogger(__name__)


def _sentinel_retry_key(config: TronFreezeSettings) -> str:
    return f"sentinel_retry:{config.sentinel_telegram_id}"


def _retry_deadline(record: dict | None) -> datetime | None:
    if record is None:
        return None
    if not isinstance(record, dict):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。")
    value = record.get("retry_at")
    if not isinstance(value, str):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。")
    try:
        deadline = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。") from None
    if timezone.is_naive(deadline):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。")
    return deadline


def sentinel_retry_active(store, config: TronFreezeSettings, now: datetime) -> bool:
    """读取限流期限，并在过期时原子清理，避免新进程在期限内访问 Telegram。"""

    key = _sentinel_retry_key(config)
    # 配置对象可能是在另一个采集者写入待同步期限之前读取的。调用前重新查询，
    # 避免旧快照让限流期间的 Telegram 请求漏过。
    pending = TronFreezeSettings.objects.filter(pk=1).values_list("sentinel_retry_pending", flat=True).first()
    if pending is None and not TronFreezeSettings.objects.filter(pk=1).exists():
        # 来源复核后配置行可能被并发删除，缺失时必须保持关闭，不能继续访问 Telegram。
        return True
    if pending is not None:
        if not _flush_pending(store, key, pending, now):
            # 同步期间其他采集者可能写入更长的等待期限，下轮要重读配置。
            return True
    record = store.get("freeze_source_cursor", key)
    deadline = _retry_deadline(record)
    if deadline is None:
        return False
    if deadline > now:
        return True

    def check(txn: TronRedisTransaction) -> bool:
        record = txn.get("freeze_source_cursor", key)
        deadline = _retry_deadline(record)
        if deadline is None:
            return False
        if deadline > now:
            return True
        txn.delete("freeze_source_cursor", key)
        return False

    return store.atomic(check)


def _save_retry(store, key: str, deadline: datetime) -> None:
    def save(txn: TronRedisTransaction) -> None:
        previous = _retry_deadline(txn.get("freeze_source_cursor", key))
        if previous is None or previous < deadline:
            txn.put("freeze_source_cursor", key, {"retry_at": deadline.isoformat()})

    store.atomic(save)


def _pending_deadlines(raw: str | None) -> dict[str, datetime]:
    if raw is None:
        return {}
    try:
        entries = json.loads(raw)
        if not isinstance(entries, dict) or not entries:
            raise ValueError
        result = {}
        for key, value in entries.items():
            if not re.fullmatch(r"sentinel_retry:[1-9][0-9]{0,18}", key):
                raise ValueError
            result[key] = _retry_deadline({"retry_at": value})
        return result
    except (TypeError, ValueError, RecursionError, TronRedisUnavailable):
        raise DatabaseError("TRONSentinel 待同步限流记录无效。") from None


@transaction.atomic
def _stage_retry(key: str, deadline: datetime, now: datetime) -> str:
    # 在可能超时的 Redis 写入前留存期限，不能让监督器在写超时期间回收唯一记录。
    rows = TronFreezeSettings.objects.filter(pk=1)
    reserve_sqlite_write(rows, "sentinel_retry_pending")
    current = rows.select_for_update().only("sentinel_retry_pending").first()
    if current is None:
        raise DatabaseError("TRONSentinel 配置已移除。")
    deadlines = _pending_deadlines(current.sentinel_retry_pending)
    deadlines[key] = max(deadline, deadlines.get(key, deadline))
    value = json.dumps({name: until.isoformat() for name, until in deadlines.items() if until > now})
    rows.update(sentinel_retry_pending=value)
    return value


def _flush_pending(store, key: str, raw: str, now: datetime) -> bool:
    # 仅同步本账号，避免其他账号的 Redis 记录损坏时阻塞当前来源。
    deadlines = _pending_deadlines(raw)
    active = {name: until for name, until in deadlines.items() if until > now}
    if key in active:
        _save_retry(store, key, active.pop(key))
    elif len(active) == len(deadlines):
        return True
    # 同步时不持有 SQL 写锁。只在原快照仍匹配时清理，保留其他账号尚未过期的期限。
    remaining = json.dumps({name: until.isoformat() for name, until in active.items()}) if active else None
    rows = TronFreezeSettings.objects.filter(pk=1, sentinel_retry_pending=raw)
    return rows.update(sentinel_retry_pending=remaining) == 1


def remember_sentinel_retry(store, config: TronFreezeSettings, now: datetime, retry_after: int) -> None:
    key = _sentinel_retry_key(config)
    deadline = now + timedelta(seconds=max(1, retry_after))
    try:
        pending = _stage_retry(key, deadline, now)
    except DatabaseError:
        # SQL 暂不可用时仍尽力写入主存储，并保留调用方的原始限流异常。
        try:
            _save_retry(store, key, deadline)
        except TronRedisUnavailable:
            logger.error("tron.sentinel_retry_lost 限流期限写入数据库及 Redis 均失败，重启前须核对等待时间。")
        return
    try:
        _flush_pending(store, key, pending, now)
    except (DatabaseError, TronRedisUnavailable):
        logger.warning("tron.sentinel_retry_unconfirmed 无法确认限流期限已同步，当前进程继续按原期限等待。")
