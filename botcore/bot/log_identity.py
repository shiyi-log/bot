"""为 Telegram 消息处理和通知投递生成单行身份摘要。"""

import re
from typing import Any

from botcore.bot.transport import is_valid_update_id

PUBLIC_USERNAME = re.compile(r"[A-Za-z0-9_]{1,64}")
TOKEN_LIKE = re.compile(r"[0-9]{5,19}\s*:\s*[A-Za-z0-9_-]{20,}")


def telegram_log_identity(
    sender: dict[str, Any], user_id: int | None = None, *, as_chat: bool = False, fallback: str = "身份未提供",
) -> str:
    """按同一规则显示公开名称和用户名，只有显式核对过的发送者才附 Telegram ID。"""
    name_fields = ("title",) if as_chat else ("first_name", "last_name")
    name_values = (sender.get(key) for key in name_fields)
    name = " ".join(value for value in name_values if isinstance(value, str))
    name = TOKEN_LIKE.sub("[已隐藏]", " ".join(name.split()))[:128]
    name = name.replace("「", "〔").replace("」", "〕")
    username = sender.get("username")
    details = [f"@{username}"] if isinstance(username, str) and PUBLIC_USERNAME.fullmatch(username) else []
    if not as_chat and is_valid_update_id(user_id) and sender.get("id") == user_id:
        details.append(f"用户 ID {user_id}")
    if not name:
        return "，".join(details) or fallback
    return f"「{name}」" + (f"（{'，'.join(details)}）" if details else "")
