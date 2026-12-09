import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event

from django.conf import settings

try:
    import fcntl
except ImportError:  # pragma: no cover - Unix launcher only
    fcntl = None


# Use the same directory even when IDEs use different TMPDIR values.
_LOCK_DIRECTORY = Path("/tmp")


@contextmanager
def polling_process_lock(stop_event: Event, on_wait: Callable[[], None]) -> Iterator[bool]:
    """Hold the local launcher lock until supervision and worker teardown finish."""
    if fcntl is None:
        raise RuntimeError("Local polling requires Unix file locking support.")

    database_path = Path(settings.DATABASES["default"]["NAME"]).resolve()
    identity = hashlib.sha256(bytes(database_path)).hexdigest()
    lock_path = _LOCK_DIRECTORY / f"telegram-tron-bot-polling-{identity}.lock"

    # Leave the inode in place so a waiting opener and a new process share it.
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
