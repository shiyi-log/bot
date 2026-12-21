"""交易池、邮件与 Webhook 连接配置。每组独立保存，明确清空后不再继承部署参数。"""

import json
import os
import re
from ipaddress import ip_address

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from botcore.crypto import decrypt_text, encrypt_text
from botcore.models import NetworkOption
from botcore.tron.persistence import reserve_sqlite_write


FIELDS = {
    "pending": {"url", "allowed_hosts", "api_key"},
    "smtp": {"host", "port", "user", "password", "sender"},
    "webhook": {"targets"},
    "email": {"targets"},
}


class OptionConflict(Exception):
    """并发保存或响应丢失后的旧版本请求需要重新读取。"""


class OptionInputError(ValueError):
    """消息仅指明要重新检查的字段，不能包含配置内容。"""


def _host(value: str) -> bool:
    if len(value) > 253 or not value.isascii():
        return False
    try:
        ip_address(value)
    except ValueError:
        return all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                   for part in value.split("."))
    return "%" not in value


def _text(value, limit: int, *, optional=False) -> bool:
    return (isinstance(value, str) and (optional or bool(value.strip())) and len(value) <= limit
            and value.isascii() and value.isprintable())


@sensitive_variables()
def _pending(data: dict) -> dict:
    from botcore.tron.freeze_config import validate_pending_url

    url = data.get("url")
    hosts = data.get("allowed_hosts", "")
    api_key = data.get("api_key", "")
    if not _text(hosts, 2048, optional=True):
        raise OptionInputError("请使用英文逗号分隔允许的主机名。")
    names = [item.strip().lower() for item in hosts.split(",") if item.strip()]
    if any(not _host(name) for name in names):
        raise OptionInputError("允许名单只能填写主机名或 IP。")
    hosts = ",".join(dict.fromkeys(names))
    if not _text(url, 2048) or "\\" in url or "?" in url or "#" in url:
        raise OptionInputError("请检查交易池节点地址。")
    url = validate_pending_url(url, hosts)
    if not url:
        raise OptionInputError("HTTPS 节点须在允许名单内，HTTP 仅限本地或私网 IP。")
    if not _text(api_key, 1024, optional=True) or (api_key and not api_key.strip()):
        raise OptionInputError("请检查交易池 API Key 格式。")
    return {"url": url, "allowed_hosts": hosts, "api_key": api_key.strip()}


@sensitive_variables()
def _smtp(data: dict) -> dict:
    host, port = data.get("host"), data.get("port", 465)
    if not _text(host, 253) or not _host(host) or type(port) is not int or not 0 < port <= 65535:
        raise OptionInputError("请检查 SMTP 主机和端口。")
    user, password, sender = data.get("user"), data.get("password"), data.get("sender")
    if not _text(user, 320) or user != user.strip() or not _text(password, 1024):
        raise OptionInputError("请检查 SMTP 用户名和密码。")
    if not _text(sender, 320):
        raise OptionInputError("请填写有效的发件邮箱。")
    try:
        validate_email(sender)
    except ValidationError:
        raise OptionInputError("请填写有效的发件邮箱。") from None
    return {"host": host.lower(), "port": port, "user": user, "password": password, "sender": sender}


@sensitive_variables()
def _validated(key: str, data: dict) -> dict:
    if not isinstance(data, dict) or data.keys() - FIELDS[key]:
        raise OptionInputError("请检查配置组及字段。")
    if key == "pending":
        return _pending(data)
    if key == "smtp":
        return _smtp(data)

    from botcore.private_notices.providers import validate_notice_target

    targets = data.get("targets")
    if not isinstance(targets, dict) or not 1 <= len(targets) <= 500:
        raise OptionInputError("请填写 1 至 500 个通知目标。")
    try:
        for alias, address in targets.items():
            if not _text(address, 2048 if key == "webhook" else 320):
                raise ValueError
            validate_notice_target(key, alias, address)
    except (TypeError, ValueError, ValidationError):
        raise OptionInputError("请核对绑定码与接收地址。Webhook 须使用 HTTPS。") from None
    return {"targets": targets}


@sensitive_variables()
def _inherited(key: str) -> dict:
    if key == "pending":
        url = os.getenv("TRON_PENDING_API_URL", "")
        if not url:
            return {}
        return {"url": url, "allowed_hosts": os.getenv("TRON_PENDING_API_ALLOWED_HOSTS", ""),
                "api_key": os.getenv("TRON_PENDING_API_KEY", "")}
    if key == "smtp":
        data = {field: os.getenv("PRIVATE_NOTICE_SMTP_" + name, "") for field, name in (
            ("host", "HOST"), ("user", "USER"), ("password", "PASSWORD"), ("sender", "FROM"),
        )}
        if not any(data.values()):
            return {}
        return {**data, "port": int(os.getenv("PRIVATE_NOTICE_SMTP_PORT", "465"))}
    raw = os.getenv("PRIVATE_NOTICE_" + key.upper() + "S", "")
    if not raw:
        return {}
    targets = json.loads(raw)
    if not isinstance(targets, dict):
        return {}
    # 旧部署可能在同一映射中残留已失效的绑定码。保留仍符合当前
    # 绑定规则的目标，避免一个坏条目让整组历史配置全部失效。
    from botcore.private_notices.providers import validate_notice_target

    valid = {}
    for alias, address in targets.items():
        if len(valid) >= 500:
            break
        try:
            validate_notice_target(key, alias, address)
        except (TypeError, ValueError, ValidationError):
            continue
        valid[alias] = address
    return {} if not valid else {"targets": valid}


@sensitive_variables()
def _read(key: str, row: NetworkOption | None) -> tuple[dict, bool]:
    """仅无数据库记录时继承环境。显式清空与无法解密都不能重新启用旧凭据。"""
    try:
        if row is None:
            data = _inherited(key)
        else:
            document = json.loads(decrypt_text(row.ciphertext))
            if not isinstance(document, dict) or document.get("key") != key:
                return {}, True
            data = document["data"]
        return ({} if data == {} else _validated(key, data)), False
    except (ValueError, KeyError, TypeError, RecursionError, ImproperlyConfigured):
        return {}, True


def _current(key: str) -> dict:
    return _read(key, NetworkOption.objects.filter(pk=key).first())[0]


def pending_connection() -> tuple[str, str]:
    """一次读取节点与 API Key，避免并发换节点时混入其他版本的密钥。"""
    data = _current("pending")
    return data.get("url", ""), data.get("api_key", "")


def smtp_settings() -> dict:
    return _current("smtp")


def notice_targets(channel: str) -> dict[str, str]:
    if channel not in {"webhook", "email"}:
        raise ValueError("通知渠道不支持目标映射。")
    return _current(channel).get("targets", {})


def _state(key: str, row: NetworkOption | None) -> dict:
    data, invalid = _read(key, row)
    state = {
        "key": key, "version": row.version if row else 0,
        "source": "database" if row else "environment", "configured": bool(data), "invalid": invalid,
    }
    if key == "pending":
        # URL 路径也可能是凭据，只读回独立校验的主机名单。
        return {**state, "url_configured": bool(data.get("url")), "allowed_hosts": data.get("allowed_hosts", ""),
                "api_key_configured": bool(data.get("api_key"))}
    if key == "smtp":
        return {**state, "host": data.get("host", ""), "port": data.get("port", 465),
                **{k + "_configured": bool(data.get(k)) for k in ("user", "password", "sender")}}
    return {**state, "count": len(data.get("targets", {}))}


def option_states() -> list[dict]:
    rows = NetworkOption.objects.in_bulk(FIELDS)
    return [_state(key, rows.get(key)) for key in FIELDS]


@sensitive_variables()
def _updated(key: str, row: NetworkOption | None, changes: dict) -> dict:
    if "clear" in changes:
        if len(changes) != 1 or changes["clear"] is not True:
            raise OptionInputError("清空配置只能单独提交 clear=true。")
        return {}
    if not changes or changes.keys() - FIELDS[key]:
        raise OptionInputError("请只提交本组支持的修改字段。")
    previous, invalid = _read(key, row)
    if invalid and changes.keys() != FIELDS[key]:
        raise OptionInputError("现有配置不可用，请完整重新填写或清空该组。")
    updated = _validated(key, {**previous, **changes})
    if key == "pending" and previous.get("api_key") and "url" in changes and "api_key" not in changes:
        raise OptionInputError("更换节点时请重新填写或明确清空 API Key。")
    if key == "smtp" and previous:
        changed_server = any(updated[k] != previous[k] for k in ("host", "port"))
        if changed_server and not {"user", "password", "sender"} <= changes.keys():
            raise OptionInputError("更换 SMTP 服务时请重新填写用户名、密码和发件邮箱。")
        if updated["user"] != previous["user"] and "password" not in changes:
            raise OptionInputError("更改 SMTP 用户名时请重新填写密码。")
    return updated


@sensitive_variables()
@transaction.atomic
def save_option(key: str, version: int, changes: dict, *, operator_id: int) -> dict:
    if key not in FIELDS or type(version) is not int or not 0 <= version < 2**63 - 1 or not isinstance(changes, dict):
        raise OptionInputError("请核对配置组及版本。")
    items = NetworkOption.objects.filter(pk=key)
    reserve_sqlite_write(items, "version")
    operator = get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
    ).first()
    if not operator or not operator.get_username().strip():
        raise PermissionDenied("需要具名员工超级管理员。")
    old = items.select_for_update().first()
    if version != (old.version if old else 0):
        raise OptionConflict
    data = _updated(key, old, changes)
    encrypted = encrypt_text(json.dumps({"key": key, "data": data}, separators=(",", ":")))
    row = old or NetworkOption(key=key)
    row.ciphertext = encrypted
    row.version = version + 1
    try:
        row.save(force_insert=old is None)
    except IntegrityError:
        # 不同管理员同时首次保存同组，唯一键只允许一人成功。
        if old:
            raise
        raise OptionConflict from None
    LogEntry.objects.log_actions(
        user_id=operator.pk, queryset=[row], action_flag=CHANGE if old else ADDITION,
        change_message=f"保存网络配置 {key}，版本 {row.version}。",
    )
    return _state(key, row)
