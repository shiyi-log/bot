"""持久保存 TRON 游标、事件、提醒和待发通知。"""

import json
from collections.abc import Callable, Iterator
from datetime import datetime
from enum import Enum
from functools import lru_cache
from typing import Any, TypeVar
from uuid import uuid4

from django.conf import settings
from redis import Redis
from redis.client import Pipeline
from redis.exceptions import AuthenticationError, AuthorizationError, NoPermissionError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError, WatchError
from redis.exceptions import TimeoutError as RedisTimeoutError


_Result = TypeVar("_Result")
_Record = dict[str, Any]
_TRANSACTION_RETRIES = 8
_DUE_COLLECTIONS = {"notifications", "bark_notifications", "recharge_checks", "freeze_checks", "freeze_group_notices"}
_ACCESS_ERRORS = (AuthenticationError, AuthorizationError, NoPermissionError)
_TRANSPORT_ERRORS = (RedisConnectionError, RedisTimeoutError)


class TronRedisDiagnostic(Enum):
    """可安全写入运行日志的固定诊断。"""

    MISSING_URL = "请配置 TRON_REDIS_URL 或 REDIS_URL 后启动 TRON 持久存储。"
    INVALID_URL = "TRON Redis 连接配置无效。请检查持久 Redis 的连接地址格式。"
    ACCESS_DENIED = "TRON Redis 拒绝访问。请检查连接凭据和用户权限。"
    CONNECTION_UNAVAILABLE = "无法连接 TRON Redis。请检查 Redis 服务、网络和连接配置。"
    UNINITIALIZED = "TRON Redis 持久存储尚未初始化。请核对命名空间及初始化状态。"
    UNCONFIRMED = "无法确认 TRON Redis 事务的提交结果。"


class TronRedisUnavailable(RuntimeError):
    """Redis 状态无法读取或提交。"""

    def __init__(self, message: str | TronRedisDiagnostic = "") -> None:
        self.diagnostic = message if isinstance(message, TronRedisDiagnostic) else None
        super().__init__(self.diagnostic.value if self.diagnostic else message)


def _redis_io_error(error: Exception, fallback: str) -> TronRedisUnavailable:
    if isinstance(error, _ACCESS_ERRORS):
        return TronRedisUnavailable(TronRedisDiagnostic.ACCESS_DENIED)
    if isinstance(error, _TRANSPORT_ERRORS):
        return TronRedisUnavailable(TronRedisDiagnostic.CONNECTION_UNAVAILABLE)
    return TronRedisUnavailable(fallback)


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

    def __init__(self, pipeline: Pipeline, prefix: str, *, watched_collections: set[str] | None = None) -> None:
        self._pipeline = pipeline
        self._prefix = prefix
        self._records: dict[str, dict[str, str | None]] = {}
        self._ids: dict[str, int] = {}
        self._due: dict[str, dict[str, float | None]] = {}
        self._watched_collections = set(watched_collections or ())

    def _watch_collection(self, collection: str) -> None:
        if collection not in self._watched_collections:
            self._pipeline.watch(f"{self._prefix}:records:{collection}")
            self._watched_collections.add(collection)

    def get(self, collection: str, key: int | str) -> _Record | None:
        field = str(key)
        pending = self._records.get(collection, {})
        if field in pending:
            raw = pending[field]
        else:
            self._watch_collection(collection)
            raw = self._pipeline.hget(f"{self._prefix}:records:{collection}", field)
        return _decode(raw) if raw is not None else None

    def records(self, collection: str) -> list[_Record]:
        """Read a complete record collection inside the watched transaction."""
        self._watch_collection(collection)
        pending = self._records.get(collection, {})
        raw_records = self._pipeline.hgetall(f"{self._prefix}:records:{collection}")
        records: dict[str, _Record] = {}
        for field, raw in raw_records.items():
            field = field.decode() if isinstance(field, bytes) else field
            if raw is not None:
                records[str(field)] = _decode(raw)
        for field, raw in pending.items():
            if raw is None:
                records.pop(field, None)
            else:
                records[field] = _decode(raw)
        return list(records.values())

    def count(self, collection: str) -> int:
        """在 watched hash 上常量时间读取记录数量。"""
        self._watch_collection(collection)
        if self._records.get(collection):
            raise RuntimeError("不能在含有待写记录的事务中读取集合数量。")
        return int(self._pipeline.hlen(f"{self._prefix}:records:{collection}"))

    def put(self, collection: str, key: int | str, record: _Record) -> None:
        value = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if collection in _DUE_COLLECTIONS:
            # 同一到期时间按数字编号排序，租约存续期间不把任务交给另一发送者。
            member = f"{int(key):020d}"
            score = None
            if collection in ("recharge_checks", "freeze_checks") or record["status"] == "pending":
                score = _score(record["next_attempt_at"])
                if record.get("lease_until"):
                    score = max(score, _score(record["lease_until"]))
            self._due.setdefault(collection, {})[member] = score
        self._records.setdefault(collection, {})[str(key)] = value

    def delete(self, collection: str, key: int | str) -> None:
        """删除记录及其到期索引，保留来源去重索引。"""
        if collection in _DUE_COLLECTIONS:
            self._due.setdefault(collection, {})[f"{int(key):020d}"] = None
        self._records.setdefault(collection, {})[str(key)] = None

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

    def _queue_writes(self, revision_key: str) -> str | None:
        hashes: dict[str, dict[str, str | None] | dict[str, int]] = {
            f"{self._prefix}:records:{collection}": values for collection, values in self._records.items()
        }
        if self._ids:
            hashes[f"{self._prefix}:sequences"] = self._ids
        indexes = {f"{self._prefix}:{collection}:due": values for collection, values in self._due.items()}
        key_types = dict.fromkeys(hashes, "hash")
        key_types.update(dict.fromkeys(indexes, "zset"))
        if key_types:
            # EXEC 不会回滚执行阶段的类型错误。先观察键，再核对类型，防止校验后被改写。
            self._pipeline.watch(*key_types)
            for key, expected in key_types.items():
                actual = self._pipeline.type(key)
                if actual not in ("none", expected, b"none", expected.encode("ascii")):
                    raise TronRedisUnavailable("TRON Redis 存储键类型异常。")

        self._pipeline.multi()
        for key, values in hashes.items():
            writes = {field: value for field, value in values.items() if value is not None}
            deleted = [field for field, value in values.items() if value is None]
            if writes:
                self._pipeline.hset(key, mapping=writes)
            if deleted:
                self._pipeline.hdel(key, *deleted)
        for due_key, scores in indexes.items():
            due = {member: score for member, score in scores.items() if score is not None}
            finished = [member for member, score in scores.items() if score is None]
            if due:
                self._pipeline.zadd(due_key, due)
            if finished:
                self._pipeline.zrem(due_key, *finished)
        if not hashes:
            return None
        revision = uuid4().hex
        self._pipeline.set(revision_key, revision)
        return revision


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
        except (RedisError, UnicodeError) as error:
            raise _redis_io_error(error, "无法读取 TRON Redis。") from None

    def records(self, collection: str) -> list[_Record]:
        try:
            return [_decode(raw) for raw in self._client.hvals(f"{self._prefix}:records:{collection}")]
        except (RedisError, UnicodeError) as error:
            raise _redis_io_error(error, "无法读取 TRON Redis。") from None

    def scan_records(self, collection: str, *, count: int) -> Iterator[tuple[str, _Record]]:
        """逐页读取一个记录集合，调用方应在提交前重新读取待修改记录。"""
        try:
            for field, raw in self._client.hscan_iter(f"{self._prefix}:records:{collection}", count=count):
                yield field, _decode(raw)
        except (RedisError, UnicodeError) as error:
            raise _redis_io_error(error, "无法扫描 TRON Redis 记录。") from None

    def due_notifications(self, now: datetime, limit: int) -> list[int]:
        return self._due_ids("notifications", now, limit)

    def due_bark_notifications(self, now: datetime, limit: int) -> list[int]:
        return self._due_ids("bark_notifications", now, limit)

    def due_freeze_checks(self, now: datetime, limit: int) -> list[int]:
        return self._due_ids("freeze_checks", now, limit)

    def due_freeze_group_notices(self, now: datetime, limit: int) -> list[int]:
        return self._due_ids("freeze_group_notices", now, limit)

    def due_recharge_checks(self, now: datetime, limit: int) -> list[int]:
        return self._due_ids("recharge_checks", now, limit)

    def _due_ids(self, collection: str, now: datetime, limit: int) -> list[int]:
        if limit <= 0:
            return []
        try:
            keys = self._client.zrangebyscore(
                f"{self._prefix}:{collection}:due", "-inf", now.timestamp(), start=0, num=limit,
            )
            return [int(key) for key in keys]
        except (RedisError, ValueError) as error:
            message = {
                "notifications": "无法读取 TRON Redis 待发通知。",
                "bark_notifications": "无法读取 TRON Redis 待发 Bark 通知。",
                "recharge_checks": "无法读取 TRON Redis 充值核对任务。",
                "freeze_checks": "无法读取 USDT 多签回执核对任务。",
                "freeze_group_notices": "无法读取冻结群组通知。",
            }[collection]
            raise _redis_io_error(error, message) from None

    def atomic(self, callback: Callable[[TronRedisTransaction], _Result]) -> _Result:
        """冲突时重读并重试。回调不得执行不可重试的外部操作。"""
        revision_key = f"{self._prefix}:revision"
        for _ in range(_TRANSACTION_RETRIES):
            try:
                with self._client.pipeline() as pipeline:
                    watched_keys = [revision_key]
                    if self._require_initialized:
                        watched_keys.append(f"{self._prefix}:records:meta")
                    pipeline.watch(*watched_keys)
                    watched_collections = {"meta"} if self._require_initialized else set()
                    transaction = TronRedisTransaction(
                        pipeline, self._prefix, watched_collections=watched_collections,
                    )
                    if self._require_initialized and not transaction.get("meta", "initialized"):
                        raise TronRedisUnavailable(TronRedisDiagnostic.UNINITIALIZED)
                    result = callback(transaction)
                    revision = transaction._queue_writes(revision_key)
                    try:
                        pipeline.execute()
                    except (WatchError, RedisConnectionError, RedisTimeoutError) as error:
                        if isinstance(error, WatchError) and not isinstance(
                            error.__cause__ or error.__context__, _TRANSPORT_ERRORS,
                        ):
                            raise
                        # redis-py 也用 WatchError 报告连接丢失。此时 EXEC 可能已生效，不能重跑回调。
                        if revision is None:
                            raise TronRedisUnavailable(TronRedisDiagnostic.UNCONFIRMED) from None
                        try:
                            visible_revision = self._client.get(revision_key)
                        except (RedisError, UnicodeError):
                            raise TronRedisUnavailable(TronRedisDiagnostic.UNCONFIRMED) from None
                        if visible_revision not in (
                            revision, revision.encode("ascii"),
                        ):
                            raise TronRedisUnavailable(TronRedisDiagnostic.UNCONFIRMED) from None
                    return result
            except WatchError:
                continue
            except (RedisError, UnicodeError) as error:
                raise _redis_io_error(error, "无法提交 TRON Redis 事务。") from None
        raise TronRedisUnavailable("TRON Redis 写入冲突，请重试。")


@lru_cache(maxsize=8)
def _open_store(url: str, prefix: str, require_initialized: bool) -> TronRedisStore:
    """按连接地址、命名空间和初始化要求复用连接池。"""
    try:
        client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=2)
    except (RedisError, ValueError):
        raise TronRedisUnavailable(TronRedisDiagnostic.INVALID_URL) from None
    return TronRedisStore(client, prefix, require_initialized=require_initialized)


def get_tron_store(*, require_initialized: bool = True) -> TronRedisStore:
    url = getattr(settings, "TRON_REDIS_URL", "") or getattr(settings, "REDIS_URL", "")
    if not url:
        raise TronRedisUnavailable(TronRedisDiagnostic.MISSING_URL)
    prefix = getattr(settings, "TRON_REDIS_PREFIX", "") or "telegram-tron-bot:local"
    store = _open_store(url, prefix, require_initialized)
    if require_initialized and not store.get("meta", "initialized"):
        raise TronRedisUnavailable(TronRedisDiagnostic.UNINITIALIZED)
    return store
