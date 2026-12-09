"""Thread-safe rate limiting for repeated runtime warnings."""

import threading
import time

from botcore.runtime_logging.events import RuntimeLogValue


class RuntimeWarningLimiter:
    """Limit repeated CLI warnings per local object and operation."""

    def __init__(self, interval: float = 60) -> None:
        self.interval = interval
        self._last_emissions: dict[tuple[RuntimeLogValue, ...], float] = {}
        self._lock = threading.Lock()

    def permits(self, *key: RuntimeLogValue) -> bool:
        """Allow the first occurrence and later occurrences after the interval."""
        now = time.monotonic()
        with self._lock:
            previous = self._last_emissions.get(key)
            if previous is not None and now - previous < self.interval:
                return False
            self._last_emissions[key] = now
            return True
