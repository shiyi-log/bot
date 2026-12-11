import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event

from django.conf import settings

from config.database_identity import database_identity

try:
    import fcntl
except ImportError:  # pragma: no cover - 仅 Unix 启动器使用
    fcntl = None


# 不同 IDE 使用不同 TMPDIR 时仍共享锁。
_LOCK_DIRECTORY = Path("/tmp")


@contextmanager
def local_database_process_lock(
    worker: str, stop_event: Event, on_wait: Callable[[], None],
) -> Iterator[bool]:
    """按任务和数据库持有本地进程锁，直到任务退出。"""
    if fcntl is None:
        raise RuntimeError("Local background workers require Unix file locking support.")

    identity = hashlib.sha256(database_identity(settings.DATABASES["default"])).hexdigest()
    lock_path = _LOCK_DIRECTORY / f"telegram-tron-bot-{worker}-{identity}.lock"

    # 保留锁文件的 inode，让等待进程和新进程始终使用同一把锁。
    with lock_path.open("a+") as lock_file:
        reported_wait = False
        while not stop_event.is_set():
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if not reported_wait:
                    on_wait()
                    reported_wait = True
                stop_event.wait(1)
            else:
                yield not stop_event.is_set()
                return
        yield False
