"""保存需要在数据库建立连接前读取的启动配置。"""

import json
import os
import stat
from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.utils.crypto import constant_time_compare, salted_hmac

from config.connection_options import connection_fields, edit_connection, public_options
from config.database import database_settings

try:
    import fcntl
except ImportError:  # pragma: no cover - 本项目在 Unix 启动器上提供配置写入
    fcntl = None


_DATABASE = "database_url"
_REDIS = "tron_redis_url"
_FIELDS = {_DATABASE: "database", _REDIS: "redis"}
_STRUCTURED_FIELDS = {_FIELDS[field]: field for field in _FIELDS}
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


class RuntimeConnectionConflict(ValueError):
    """页面读取后配置或当前进程的启动快照已更改。"""


def _version(scope: str, value: object) -> str:
    # 仅在管理请求中计算，保持旧版启动文件格式。禁止将连接地址的无密钥摘要返回给浏览器。
    payload = json.dumps(value, sort_keys=True, ensure_ascii=True)
    return salted_hmac(f"bot.runtime-connections.v1.{scope}", payload, algorithm="sha256").hexdigest()[:32]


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


def _editable_fields(field: str, url: str) -> dict | None:
    # 旧部署的 Redis 环境变量可能包含额外驱动参数，不能将其静默改写成简化 URI。
    try:
        _validate_changes({field: url})
        return connection_fields(_FIELDS[field], url)
    except ValueError:
        return None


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
        self._startup = self._read()
        self.database_url = self._selection(_DATABASE, self._startup)[0]
        self.tron_redis_url = self._selection(_REDIS, self._startup)[0]
        # 仅表示本进程选定启动配置的时间，不能替代驱动连接和 worker 就绪检查。
        self._effective_at = datetime.now(UTC).isoformat()

    @property
    def enabled(self) -> bool:
        return self._path is not None and fcntl is not None

    def _selection(self, field: str, saved: Mapping[str, str]) -> tuple[str, str, bool, str | None]:
        environment = self._environment[field]
        if environment is not None:
            return environment, "environment", False, None
        if field in saved:
            value = saved[field]
            if field == _REDIS and not value:
                value = self._redis_fallback
                return value, "settings", bool(value), self._fallback_source if value else None
            return value, "settings", False, None
        if self._dotenv[field]:
            return self._dotenv[field], "settings", False, None
        if field == _REDIS and self._redis_fallback:
            return self._redis_fallback, self._fallback_source, True, self._fallback_source
        return "", "default", False, None

    def _revision(self, saved: Mapping[str, str]) -> str:
        # 保存与撤销均绑定同一份文件和进程快照，避免在另一代进程上撤销不同的配置。
        return _version("revision", [
            saved, self._startup, self._environment, self._dotenv, self._redis_fallback, self._fallback_source,
        ])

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
            raw = json.loads(contents)
            if not isinstance(raw, dict):
                raise RuntimeConnectionStorageError()
            return _validate_changes(raw)
        except (OSError, ValueError, RecursionError):
            raise RuntimeConnectionStorageError() from None

    def _status(
        self,
        saved: Mapping[str, str],
        *,
        include_options: bool,
        save_result: dict[str, object] | None = None,
    ) -> dict:
        status = {}
        lifecycle = {}
        restart_required = False
        for field, label in _FIELDS.items():
            url, source, fallback_used, fallback_source = self._selection(field, saved)
            running_url = getattr(self, field)
            pending_restart = url != running_url
            restart_required |= pending_restart
            status[label] = {
                "configured": bool(url),
                "source": source,
                "editable": self.enabled and self._environment[field] is None,
            }
            if not include_options:
                continue
            lifecycle[label] = {
                "saved_version": _version(label, saved[field]) if field in saved else None,
                "effective_version": _version(label, running_url),
                "effective_at": self._effective_at,
                "next_start_version": _version(label, url),
                "pending_restart": pending_restart,
                "fallback_used": fallback_used,
                "fallback_source": fallback_source,
            }
            if status[label]["editable"]:
                fields = _editable_fields(field, url)
                if fields is not None:
                    status[label]["options"] = public_options(fields)
        result = {**status, "restart_required": restart_required}
        if include_options:
            result["lifecycle"] = lifecycle
            result["revision"] = self._revision(saved)
        if include_options and save_result is not None:
            result["save_result"] = save_result
        return result

    def status(self, *, include_options: bool = False) -> dict:
        saved = self._read()
        return self._status(saved, include_options=include_options)

    def _merge(self, existing: dict[str, str], changes: Mapping[str, object]) -> dict[str, str]:
        # 密码和省略字段均以锁内重读的配置为准，不使用进程启动时的快照。
        saved = existing.copy()
        errors = {}
        for key, change in changes.items():
            field = _STRUCTURED_FIELDS.get(key, key)
            url = self._selection(field, existing)[0]
            try:
                if key == field:
                    change = _validate_changes({field: change})[field]
                result = edit_connection(_FIELDS[field], _editable_fields(field, url), change, legacy=key == field)
                if result is not None:
                    saved.update(_validate_changes({field: result}))
            except RuntimeConnectionValidationError as error:
                errors[key] = error.field_errors[field]
            except ValueError:
                errors[key] = "请检查连接字段。更换主机、端口、协议或账号时须重新填写已有密码。"
        if errors:
            raise RuntimeConnectionValidationError(errors)
        return saved

    def _restore_startup(self, existing: dict[str, str], fields: list[str]) -> dict[str, str]:
        # 撤销尚未应用的编辑时，恢复原覆盖是否存在的语义，避免把环境凭证复制到本地文件。
        saved = existing.copy()
        for key in fields:
            field = _STRUCTURED_FIELDS[key]
            if self._selection(field, existing)[0] == getattr(self, field):
                raise RuntimeConnectionValidationError({key: "仅可撤销尚未重启生效的配置。"})
            if field in self._startup:
                saved[field] = self._startup[field]
            else:
                saved.pop(field, None)
        return saved

    def save(
        self, changes: Mapping[str, object], *, include_options: bool = False, expected_revision: str | None = None,
    ) -> dict:
        path = self._path
        restore = changes.get("restore_startup")
        if "restore_startup" in changes:
            if (
                len(changes) != 1 or expected_revision is None or not isinstance(restore, list) or not restore
                or any(not isinstance(key, str) or key not in _STRUCTURED_FIELDS for key in restore)
                or len(set(restore)) != len(restore)
            ):
                raise RuntimeConnectionValidationError({"non_field_errors": "请按当前版本单独提交需要撤销的连接项。"})
        elif not changes or changes.keys() - _FIELDS.keys() - _STRUCTURED_FIELDS.keys() or any(
            field in changes and label in changes for field, label in _FIELDS.items()
        ):
            raise RuntimeConnectionValidationError({"non_field_errors": "包含未支持或重复的连接设置。"})
        if path is None or fcntl is None:
            raise RuntimeConnectionReadOnly(tuple(changes))
        read_only = tuple(
            key for key in (restore or changes) if self._environment[_STRUCTURED_FIELDS.get(key, key)] is not None
        )
        if read_only:
            raise RuntimeConnectionReadOnly(read_only)

        lock_path = path.with_name(f"{path.name}.lock")
        temp_path = None
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(descriptor, "w") as lock:
                if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                    raise RuntimeConnectionStorageError()
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                existing = self._read()
                before = self._revision(existing) if include_options or expected_revision is not None else None
                if expected_revision is not None and not constant_time_compare(expected_revision, before):
                    raise RuntimeConnectionConflict()
                saved = self._restore_startup(existing, restore) if restore else self._merge(existing, changes)
                if saved == existing:
                    return self._status(
                        saved,
                        include_options=include_options,
                        save_result={"state": "unchanged", "verified": True, "before_revision": before},
                    )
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
                if self._read() != saved:
                    raise RuntimeConnectionStorageError()
                return self._status(
                    saved,
                    include_options=include_options,
                    save_result={"state": "saved", "verified": True, "before_revision": before},
                )
        except OSError:
            raise RuntimeConnectionStorageError() from None
        finally:
            if temp_path is not None:
                with suppress(OSError):
                    temp_path.unlink(missing_ok=True)
