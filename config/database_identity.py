import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def database_identity(database: Mapping[str, Any]) -> bytes:
    """为本地锁和 Redis 命名空间提供不含凭据的稳定数据库标识。"""
    if database.get("ENGINE") != "django.db.backends.mysql":
        # 保留既有 SQLite 路径标识，升级后继续使用相同的锁与 Redis 命名空间。
        return bytes(Path(database["NAME"]).resolve())

    host = database.get("HOST") or "localhost"
    if host.startswith("/"):
        endpoint = ("socket", str(Path(host).resolve()))
    else:
        endpoint = ("host", host.rstrip(".").lower(), int(database.get("PORT") or 3306))
    return json.dumps(("mysql", endpoint, str(database["NAME"])), separators=(",", ":")).encode()
