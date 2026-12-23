"""在启动连接 URI 与只写的局部编辑字段之间转换。"""

from ipaddress import IPv6Address
from urllib.parse import parse_qs, quote, unquote, urlsplit


_COMMON = {"host", "port", "username", "password"}
_FIELDS = {"database": _COMMON | {"name"}, "redis": _COMMON | {"db", "tls"}}
_DEFAULT_PORTS = {"database": 3306, "redis": 6379}


def connection_fields(kind: str, url: str) -> dict:
    """调用者先按现有启动契约校验 URI，返回值包含私密字段，仅供本地合并。"""
    parts = urlsplit(url)
    if parts.netloc.endswith(":"):
        raise ValueError
    fields = {
        "host": _host(parts.hostname or "") if url else "",
        "port": parts.port or _DEFAULT_PORTS[kind],
        # 无法无损解码的旧地址仅允许整项替换，避免局部编辑改写原凭据。
        "username": unquote(parts.username or "", errors="strict"),
        "password": unquote(parts.password or "", errors="strict"),
    }
    path = parts.path.removeprefix("/")
    if kind == "database":
        fields["name"] = unquote(path, errors="strict")
        if url and (not fields["name"].strip() or not fields["username"].strip()):
            raise ValueError
    else:
        fields["db"] = int(path or parse_qs(parts.query).get("db", ["0"])[0])
        fields["tls"] = parts.scheme == "rediss"
    return fields


def public_options(fields: dict) -> dict:
    return {
        "port": fields["port"],
        "username_configured": bool(fields["username"]),
        "password_configured": bool(fields["password"]),
        **({"db": fields["db"], "tls": fields["tls"]} if "db" in fields else {}),
    }


def _host(value: str) -> str:
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
        IPv6Address(value)
    if not value or any(c.isspace() or c in "/?#@[]%\\" for c in value):
        raise ValueError
    if ":" in value:
        IPv6Address(value)
    return value.lower()


def _apply_fields(kind: str, current: dict, changes: object) -> dict:
    if not isinstance(changes, dict) or not changes or changes.keys() - _FIELDS[kind]:
        raise ValueError
    merged = current.copy()
    for key, value in changes.items():
        if key == "port":
            if type(value) is not int or not 1 <= value <= 65535:
                raise ValueError
        elif key == "db":
            if type(value) is not int or not 0 <= value <= 2**31 - 1:
                raise ValueError
        elif key == "tls":
            if not isinstance(value, bool):
                raise ValueError
        else:
            if not isinstance(value, str):
                raise ValueError
            # 密码输入框可能提交空格、制表符或换行。空白密码表示保留现值，
            # 不能因为控制字符校验顺序而把这个 no-op 变成错误。
            if key == "password" and not value.strip():
                continue
            if any(not c.isprintable() for c in value):
                raise ValueError
            if key == "host":
                value = _host(value)
            if kind == "database" and key in {"name", "username"} and not value.strip():
                raise ValueError
        merged[key] = value
    return merged


def _build_url(kind: str, fields: dict) -> str:
    host = _host(fields["host"])
    if ":" in host:
        host = f"[{host}]"
    auth = quote(fields["username"], safe="")
    if fields["password"]:
        auth += ":" + quote(fields["password"], safe="")
    if auth:
        auth += "@"
    if kind == "database":
        scheme = "mysql"
        path = quote(fields["name"], safe="")
    else:
        scheme = "rediss" if fields["tls"] else "redis"
        path = str(fields["db"])
    return f"{scheme}://{auth}{host}:{fields['port']}/{path}"


def edit_connection(kind: str, current: dict | None, change: object, *, legacy: bool) -> str | None:
    """保留旧 URI 写入方式。旧凭据只能在同一主机、端口、协议和账户上复用。"""
    if legacy:
        if change == "":
            return ""
        updated = connection_fields(kind, change)
        password = updated["password"]
        if password.strip() or (not password and current is not None and not current["password"]):
            # redis-py 对协议前缀区分大小写，保留地址其余部分的原始编码。
            scheme, tail = change.split(":", 1)
            return f"{scheme.lower()}:{tail}"
    else:
        if current is None:
            raise ValueError
        updated = _apply_fields(kind, current, change)
        if updated == current:
            return None
        password = change.get("password", "")
    if not password.strip():
        if current is None or (current["password"] and any(
            current.get(key) != updated.get(key) for key in ("host", "port", "username", "tls")
        )):
            raise ValueError
        updated["password"] = current["password"]
    return _build_url(kind, updated)
