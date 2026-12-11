"""根据当前环境配置 SQLite 或 MySQL。"""

from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured


_MYSQL_URL_ERROR = "DATABASE_URL 必须是 mysql://用户名:密码@主机:端口/数据库 格式。"


def database_settings(base_dir: Path, sqlite_name: str, url: str) -> dict:
    url = url.strip()
    if not url:
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": base_dir / sqlite_name}

    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ImproperlyConfigured(_MYSQL_URL_ERROR) from None
    name = unquote(parts.path.removeprefix("/"))
    user = unquote(parts.username or "")
    password = unquote(parts.password or "")
    if (
        parts.scheme != "mysql" or not host or not user or not name or "/" in name
        or parts.query or parts.fragment or port == 0 or "\0" in name + user + password
    ):
        raise ImproperlyConfigured(_MYSQL_URL_ERROR)

    return {
        "ENGINE": "django.db.backends.mysql",
        "NAME": name,
        "USER": user,
        "PASSWORD": password,
        "HOST": host,
        "PORT": str(port or 3306),
        "OPTIONS": {"charset": "utf8mb4", "isolation_level": "read committed", "connect_timeout": 5},
    }
