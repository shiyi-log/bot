"""持久保存 TRON 游标、事件、提醒和待发通知。"""

import json
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from typing import Any, TypeVar
from uuid import uuid4

from django.conf import settings
from redis import Redis
from redis.client import Pipeline
from redis.exceptions import RedisError, WatchError


_Result = TypeVar("_Result")
_Record = dict[str, Any]
_TRANSACTION_RETRIES = 8
_UNINITIALIZED = "TRON Redis 持久存储尚未初始化。"


class TronRedisUnavailable(RuntimeError):
    """Redis 状态无法读取或提交。"""


def _decode(raw: str) -> _Record:
    try:
        record = json.loads(raw)
    except (TypeError, ValueError):
        raise TronRedisUnavailable("TRON Redis 记录无法读取。") from None
    if not isinstance(record, dict):
        raise TronRedisUnavailable("TRON Redis 记录格式无效。")
    return record


def _score(value: str) -> float:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("TRON 通知时间必须包含时区。")
    return timestamp.timestamp()


class TronRedisTransaction:
    """在观察版本期间读取记录，并在一次事务中提交全部修改。"""

    def __init__(self, pipeline: Pipeline, prefix: str) -> None:
        self._pipeline = pipeline
        self._prefix = prefix
        self._records: dict[str, dict[str, str]] = {}
        self._ids: dict[str, int] = {}
        self._due: dict[str, float | None] = {}

    def get(self, collection: str, key: int | str) -> _Record | None:
        field = str(key)
        raw = self._records.get(collection, {}).get(field)
        if raw is None:
            raw = self._pipeline.hget(f"{self._prefix}:records:{collection}", field)
        return _decode(raw) if raw is not None else None

    def put(self, collection: str, key: int | str, record: _Record) -> None:
        value = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if collection == "notifications":
            # 同一到期时间按数字编号排序，租约存续期间不把任务交给另一发送者。
            member = f"{int(key):020d}"
            score = None
            if record["status"] == "pending":
                score = _score(record["next_attempt_at"])
                if record.get("lease_until"):
                    score = max(score, _score(record["lease_until"]))
            self._due[member] = score
        self._records.setdefault(collection, {})[str(key)] = value

    def _last_id(self, collection: str) -> int:
        if collection in self._ids:
            return self._ids[collection]
        raw = self._pipeline.hget(f"{self._prefix}:sequences", collection)
        try:
            value = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            raise TronRedisUnavailable("TRON Redis 记录编号无效。") from None
        if value < 0:
            raise TronRedisUnavailable("TRON Redis 记录编号无效。")
        return value

    def next_id(self, collection: str) -> int:
        identifier = self._last_id(collection) + 1
        self._ids[collection] = identifier
        return identifier

    def reserve_id(self, collection: str, identifier: int) -> None:
        """保留导入记录的编号，后续新增记录继续分配递增编号。"""
        self._ids[collection] = max(self._last_id(collection), identifier)

    def _commit(self) -> None:
        self._pipeline.multi()
        for collection, values in self._records.items():
            self._pipeline.hset(f"{self._prefix}:records:{collection}", mapping=values)
        if self._ids:
            self._pipeline.hset(f"{self._prefix}:sequences", mapping=self._ids)
        due = {member: score for member, score in self._due.items() if score is not None}
        finished = [member for member, score in self._due.items() if score is None]
        if due:
            self._pipeline.zadd(f"{self._prefix}:notifications:due", due)
        if finished:
            self._pipeline.zrem(f"{self._prefix}:notifications:due", *finished)
        if self._records or self._ids:
            self._pipeline.set(f"{self._prefix}:revision", uuid4().hex)
        self._pipeline.execute()


class TronRedisStore:
    """共享按区块提交和通知租约的原子边界。"""

    def __init__(self, client: Redis, prefix: str, *, require_initialized: bool = False) -> None:
        self._client = client
        self._prefix = f"{prefix}:tron:v1"
        self._require_initialized = require_initialized

    def get(self, collection: str, key: int | str) -> _Record | None:
        try:
            raw = self._client.hget(f"{self._prefix}:records:{collection}", str(key))
            return _decode(raw) if raw is not None else None
        except (RedisError, UnicodeError):
            raise TronRedisUnavailable("无法读取 TRON Redis。") from None

    def records(self, collection: str) -> list[_Record]:
        try:
            return [_decode(raw) for raw in self._client.hvals(f"{self._prefix}:records:{collection}")]
        except (RedisError, UnicodeError):
            raise TronRedisUnavailable("无法读取 TRON Redis。") from None

    def due_notifications(self, now: datetime, limit: int) -> list[int]:
        if limit <= 0:
            return []
        try:
            keys = self._client.zrangebyscore(
                f"{self._prefix}:notifications:due", "-inf", now.timestamp(), start=0, num=limit,
            )
            return [int(key) for key in keys]
        except (RedisError, ValueError):
            raise TronRedisUnavailable("无法读取 TRON Redis 待发通知。") from None

    def atomic(self, callback: Callable[[TronRedisTransaction], _Result]) -> _Result:
        """冲突时重读并重试。回调不得执行不可重试的外部操作。"""
        for _ in range(_TRANSACTION_RETRIES):
            try:
                with self._client.pipeline() as pipeline:
                    watched_keys = [f"{self._prefix}:revision"]
                    if self._require_initialized:
                        watched_keys.append(f"{self._prefix}:records:meta")
                    pipeline.watch(*watched_keys)
                    transaction = TronRedisTransaction(pipeline, self._prefix)
                    if self._require_initialized and not transaction.get("meta", "initialized"):
                        raise TronRedisUnavailable(_UNINITIALIZED)
                    result = callback(transaction)
                    transaction._commit()
                    return result
            except WatchError:
                continue
            except (RedisError, UnicodeError):
                raise TronRedisUnavailable("无法提交 TRON Redis 事务。") from None
        raise TronRedisUnavailable("TRON Redis 写入冲突，请重试。")


@lru_cache(maxsize=8)
def _open_store(url: str, prefix: str, require_initialized: bool) -> TronRedisStore:
    try:
        client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=2)
    except (RedisError, ValueError):
        raise TronRedisUnavailable("TRON Redis 连接配置无效。") from None
    return TronRedisStore(client, prefix, require_initialized=require_initialized)


def get_tron_store(*, require_initialized: bool = True) -> TronRedisStore:
    url = getattr(settings, "TRON_REDIS_URL", "") or getattr(settings, "REDIS_URL", "")
    if not url:
        raise TronRedisUnavailable("请配置 TRON_REDIS_URL 后启动 TRON 持久存储。")
    prefix = getattr(settings, "TRON_REDIS_PREFIX", "") or "telegram-tron-bot:local"
    store = _open_store(url, prefix, require_initialized)
    if require_initialized and not store.get("meta", "initialized"):
        raise TronRedisUnavailable(_UNINITIALIZED)
    return store
