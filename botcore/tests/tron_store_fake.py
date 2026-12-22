"""不依赖 Redis 进程的测试存储，模拟事务回滚及通知到期顺序。"""

from collections.abc import Callable, Iterator
from copy import deepcopy
from datetime import datetime
from threading import RLock
from typing import Any, TypeVar


_Record = dict[str, Any]
_Result = TypeVar("_Result")


class _MemoryTransaction:
    def __init__(self, rows: dict[str, dict[str, _Record]], sequences: dict[str, int]) -> None:
        self.rows = rows
        self.sequences = sequences

    def get(self, collection: str, key: int | str) -> _Record | None:
        return deepcopy(self.rows.get(collection, {}).get(str(key)))

    def records(self, collection: str) -> list[_Record]:
        return deepcopy(list(self.rows.get(collection, {}).values()))

    def count(self, collection: str) -> int:
        return len(self.rows.get(collection, {}))

    def put(self, collection: str, key: int | str, record: _Record) -> None:
        self.rows.setdefault(collection, {})[str(key)] = deepcopy(record)

    def delete(self, collection: str, key: int | str) -> None:
        self.rows.get(collection, {}).pop(str(key), None)

    def next_id(self, collection: str) -> int:
        identifier = self.sequences.get(collection, 0) + 1
        self.sequences[collection] = identifier
        return identifier

    def reserve_id(self, collection: str, identifier: int) -> None:
        self.sequences[collection] = max(self.sequences.get(collection, 0), identifier)


class MemoryTronStore:
    def __init__(self, *, initialized: bool = True) -> None:
        self._rows: dict[str, dict[str, _Record]] = {"meta": {"initialized": {"version": 1}}} if initialized else {}
        self._sequences: dict[str, int] = {}
        self._lock = RLock()

    def get(self, collection: str, key: int | str) -> _Record | None:
        with self._lock:
            return deepcopy(self._rows.get(collection, {}).get(str(key)))

    def records(self, collection: str) -> list[_Record]:
        with self._lock:
            return deepcopy(list(self._rows.get(collection, {}).values()))

    def count(self, collection: str) -> int:
        with self._lock:
            return len(self._rows.get(collection, {}))

    def scan_records(self, collection: str, *, count: int) -> Iterator[tuple[str, _Record]]:
        with self._lock:
            rows = deepcopy(self._rows.get(collection, {}))
        yield from rows.items()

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
        due = []
        for record in self.records(collection):
            if collection not in ("recharge_checks", "freeze_checks") and record["status"] != "pending":
                continue
            ready = datetime.fromisoformat(record["next_attempt_at"])
            if record.get("lease_until"):
                ready = max(ready, datetime.fromisoformat(record["lease_until"]))
            if ready <= now:
                due.append((ready, int(record["id"])))
        return [identifier for _, identifier in sorted(due)[:limit]]

    def atomic(self, callback: Callable[[_MemoryTransaction], _Result]) -> _Result:
        with self._lock:
            transaction = _MemoryTransaction(deepcopy(self._rows), self._sequences.copy())
            result = callback(transaction)
            self._commit(transaction)
            return result

    def _commit(self, transaction: _MemoryTransaction) -> None:
        self._rows = transaction.rows
        self._sequences = transaction.sequences
