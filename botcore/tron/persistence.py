"""Database locking helpers shared by TRON monitoring and scanning."""

import hashlib
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from django.db import connection
from django.db.models import F, QuerySet

try:
    import fcntl
except ImportError:  # pragma: no cover - Unix 主机支持在生产环境中使用 SQLite。
    fcntl = None


@contextmanager
def scanner_process_lock() -> Iterator[None]:
    """让 SQLite 扫块进程串行运行，其他数据库由行锁保护。"""

    if connection.vendor != "sqlite":
        yield
        return
    if fcntl is None:
        raise RuntimeError("SQLite block scanning requires Unix file locking support.")
    database_name = str(connection.settings_dict.get("NAME", "default"))
    identity = hashlib.sha256(database_name.encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"telegram-tron-bot-scanner-{identity}.lock"
    with lock_path.open("a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def reserve_sqlite_write(queryset: QuerySet, field: str) -> None:
    """Reserve SQLite write access before reading rows in the same transaction."""
    # SQLite 忽略 select_for_update。在事务内首次读取前先执行写操作，
    # 让竞争写入者先完成，避免读取过期快照后再尝试将读锁升级为写锁。
    if connection.vendor == "sqlite":
        queryset.update(**{field: F(field)})
