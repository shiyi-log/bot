"""禁止托管回退最终核验后再提交旧应用无法安全接管的写入。"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from django.db import transaction


@contextmanager
def _maintenance_guard(root: str, conflict: type[Exception]) -> Iterator[None]:
    """托管回退核验后不得再写入旧版本无法识别的操作。提交时不等待维护锁。"""
    if not root:
        yield
        return
    try:
        import fcntl

        descriptor = os.open(Path(root) / ".maintenance.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except (ImportError, OSError):
        raise conflict("无法核验托管版本状态，请稍后重试。") from None
    with os.fdopen(descriptor, "a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise conflict("版本切换中，请稍后重试。") from None
        except OSError:
            raise conflict("无法核验托管版本状态，请稍后重试。") from None
        yield


@contextmanager
def managed_write(conflict: type[Exception]) -> Iterator[None]:
    root = os.environ.get("BOT_DEPLOY_ROOT", "")
    with _maintenance_guard(root, conflict), transaction.atomic(durable=bool(root)):
        yield
