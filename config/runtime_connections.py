"""保存需要在数据库建立连接前读取的启动配置。"""

import json
import os
import stat
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ImproperlyConfigured

from config.database import database_settings

try:
    import fcntl
except ImportError:  # pragma: no cover - 本项目在 Unix 启动器上提供配置写入
    fcntl = None


_DATABASE = "database_url"
_REDIS = "tron_redis_url"
_FIELDS = {_DATABASE: "database", _REDIS: "redis"}
_MAX_URL_LENGTH = 4096
_MAX_FILE_LENGTH = 65536
_REDIS_FORMAT = "请输入 redis:// 或 rediss:// 连接地址，数据库编号使用路径或 db 参数。"


class RuntimeConnectionValidationError(ValueError):
    def __init__(self, field_errors: dict[str, str]):
        super().__init__("连接地址格式不正确。")
        self.field_errors = field_errors


class RuntimeConnectionStorageError(RuntimeError):
    def __init__(self):
        super().__init__("连接设置文件暂不可用。")


class RuntimeConnectionReadOnly(ValueError):
    def __init__(self, fields: tuple[str, ...]):
        super().__init__("连接设置由启动环境管理。")
        self.fields = fields


def runtime_connections_path(base_dir: Path, environment: Mapping[str, str]) -> Path | None:
    disabled = environment.get("PYTHON_DOTENV_DISABLED", "").casefold() in {"1", "true", "t", "yes", "y"}
    if disabled or environment.get("BOT_DEPLOY_ROOT") or fcntl is None:
        return None
    return base_dir / ".runtime-connections.json"


def _is_redis_db(value: str) -> bool:
    return value.isascii() and value.isdecimal() and len(value) <= 10 and int(value) <= 2**31 - 1


def _is_redis_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in {"redis", "rediss"} or not parts.hostname or port == 0 or parts.fragment:
        return False
    path_db = parts.path.removeprefix("/")
    if path_db and not _is_redis_db(path_db):
        return False
    if not parts.query:
        return True
    query = parse_qs(parts.query, keep_blank_values=True)
    return not path_db and set(query) == {"db"} and len(query["db"]) == 1 and _is_redis_db(query["db"][0])


def _validate_changes(changes: Mapping[str, str]) -> dict[str, str]:
    normalized = {}
    errors = {}
    for field, raw in changes.items():
        if field not in _FIELDS:
            errors["non_field_errors"] = "包含未支持的连接设置。"
            continue
        if not isinstance(raw, str) or len(raw) > _MAX_URL_LENGTH:
            errors[field] = "连接地址须为不超过 4096 字符的文本。"
            continue
        value = raw.strip()
        if any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            or 0xD800 <= ord(character) <= 0xDFFF
            for character in value
        ):
            errors[field] = "请检查连接地址中的空白、控制字符和编码。"
            continue
        if value and field == _DATABASE:
            try:
                database_settings(Path("."), "", value)
            except ImproperlyConfigured as error:
                errors[field] = str(error)
        if value and field == _REDIS and not _is_redis_url(value):
            errors[field] = _REDIS_FORMAT
        normalized[field] = value
    if errors:
        raise RuntimeConnectionValidationError(errors)
    return normalized


class RuntimeConnections:
    """保留当前进程使用的连接，通过独立文件保存下次启动配置。"""

    def __init__(
        self,
        path: Path | None,
        *,
        database_env: str | None = None,
        tron_redis_env: str | None = None,
        database_dotenv: str = "",
        tron_redis_dotenv: str = "",
        redis_fallback: str = "",
        redis_fallback_is_environment: bool = True,
    ):
        self._path = path
        self._environment = {
            _DATABASE: database_env.strip() if database_env is not None else None,
            _REDIS: (tron_redis_env or "").strip() or None,
        }
        self._dotenv = {_DATABASE: database_dotenv.strip(), _REDIS: tron_redis_dotenv.strip()}
        self._redis_fallback = redis_fallback.strip()
        self._fallback_source = "environment" if redis_fallback_is_environment else "settings"
        saved = self._read()
        self.database_url = self._selection(_DATABASE, saved)[0]
        self.tron_redis_url = self._selection(_REDIS, saved)[0]

    @property
    def enabled(self) -> bool:
        return self._path is not None and fcntl is not None

    def _selection(self, field: str, saved: Mapping[str, str]) -> tuple[str, str]:
        environment = self._environment[field]
        if environment is not None:
            return environment, "environment"
        if field in saved:
            value = saved[field]
            if field == _REDIS and not value:
                value = self._redis_fallback
            return value, "settings"
        if self._dotenv[field]:
            return self._dotenv[field], "settings"
        if field == _REDIS and self._redis_fallback:
            return self._redis_fallback, self._fallback_source
        return "", "default"

    def _read(self) -> dict[str, str]:
        if self._path is None:
            return {}
        try:
            descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {}
        except OSError:
            raise RuntimeConnectionStorageError() from None
        try:
            with os.fdopen(descriptor, encoding="utf-8") as handle:
                mode = os.fstat(handle.fileno()).st_mode
                if not stat.S_ISREG(mode) or mode & 0o077:
                    raise RuntimeConnectionStorageError()
                contents = handle.read(_MAX_FILE_LENGTH + 1)
            if len(contents) > _MAX_FILE_LENGTH:
                raise RuntimeConnectionStorageError()
            saved = json.loads(contents)
            if not isinstance(saved, dict):
                raise RuntimeConnectionStorageError()
            return _validate_changes(saved)
        except (OSError, ValueError, RecursionError):
            raise RuntimeConnectionStorageError() from None

    def _status(self, saved: Mapping[str, str]) -> dict:
        status = {}
        effective = []
        for field, label in _FIELDS.items():
            url, source = self._selection(field, saved)
            effective.append(url)
            status[label] = {
                "configured": bool(url),
                "source": source,
                "editable": self.enabled and self._environment[field] is None,
            }
        return {**status, "restart_required": effective != [self.database_url, self.tron_redis_url]}

    def status(self) -> dict:
        return self._status(self._read())

    def save(self, changes: Mapping[str, str]) -> dict:
        path = self._path
        if path is None or fcntl is None:
            raise RuntimeConnectionReadOnly(tuple(changes))
        read_only = tuple(field for field in changes if self._environment.get(field) is not None)
        if read_only:
            raise RuntimeConnectionReadOnly(read_only)
        normalized = _validate_changes(changes)

        lock_path = path.with_name(f"{path.name}.lock")
        temp_path = None
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(descriptor, "w") as lock:
                if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                    raise RuntimeConnectionStorageError()
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                existing = self._read()
                saved = {**existing, **normalized}
                if saved == existing:
                    return self._status(saved)
                with NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=path.parent, prefix=f"{path.name}.", suffix=".tmp", delete=False,
                ) as temporary:
                    temp_path = Path(temporary.name)
                    os.fchmod(temporary.fileno(), 0o600)
                    json.dump(saved, temporary, ensure_ascii=False)
                    temporary.write("\n")
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temp_path, path)
                temp_path = None
                return self._status(saved)
        except OSError:
            raise RuntimeConnectionStorageError() from None
        finally:
            if temp_path is not None:
                with suppress(OSError):
                    temp_path.unlink(missing_ok=True)
