import json
import re
import threading
import time
from datetime import datetime
from typing import TextIO
from urllib.error import HTTPError


RuntimeLogValue = int | str | None
_UNQUOTED_VALUE = re.compile(r"[a-zA-Z0-9_./:@+-]+\Z")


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


def _escape_control_characters(text: str) -> str:
    return "".join(
        character if character.isprintable() else json.dumps(character)[1:-1]
        for character in text
    )


def _format_value(value: RuntimeLogValue) -> str:
    if isinstance(value, str) and _UNQUOTED_VALUE.fullmatch(value):
        return value
    return _escape_control_characters(json.dumps(value, ensure_ascii=False))


def format_runtime_event(
    component: str, level: str, event: str, message: str, **fields: RuntimeLogValue,
) -> str:
    """Format a single CLI event using only fields safe for the console."""
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    values = [f"{name}={_format_value(value)}" for name, value in fields.items()]
    return " ".join((timestamp, level, component, event, *values, _escape_control_characters(message)))


def write_runtime_event(
    output: TextIO, component: str, level: str, event: str, message: str, **fields: RuntimeLogValue,
) -> None:
    """Write and immediately flush a single CLI event."""
    output.write(f"{format_runtime_event(component, level, event, message, **fields)}\n")
    output.flush()


def runtime_error_fields(error: Exception) -> dict[str, RuntimeLogValue]:
    """Describe failures without exposing request URLs or response content."""
    if isinstance(error, HTTPError):
        return {"error_type": type(error).__name__, "http_status": error.code}
    return {"error_type": type(error).__name__}


def elapsed_ms(started: float) -> int:
    """Return elapsed milliseconds from a monotonic start time."""
    return round((time.monotonic() - started) * 1000)
