"""Thread-safe rate limiting for repeated runtime warnings."""

import threading
import time

from botcore.runtime_logging.events import RuntimeLogValue


class RuntimeWarningLimiter:
    """按本地对象和操作对重复的命令行警告限频。"""

    def __init__(self, interval: float = 60) -> None:
        self.interval = interval
        self._last_emissions: dict[tuple[RuntimeLogValue, ...], float] = {}
        self._lock = threading.Lock()

    def permits(self, *key: RuntimeLogValue) -> bool:
        """首次出现时允许记录，之后须等限频间隔结束才允许再次记录。"""
        now = time.monotonic()
        with self._lock:
            previous = self._last_emissions.get(key)
            if previous is not None and now - previous < self.interval:
                return False
            self._last_emissions[key] = now
            return True
