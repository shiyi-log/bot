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
except ImportError:  # pragma: no cover - SQLite production is supported on Unix hosts.
    fcntl = None


@contextmanager
def scanner_process_lock() -> Iterator[None]:
    """Serialize SQLite scanner processes; row locks cover other databases."""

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
    # SQLite ignores select_for_update. Make a write before the first in-transaction read,
    # so a competing writer can finish without forcing a stale read-to-write lock upgrade.
    if connection.vendor == "sqlite":
        queryset.update(**{field: F(field)})
