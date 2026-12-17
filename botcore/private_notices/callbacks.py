"""私聊通知操作必须来自消息所属私聊的本人。"""

from dataclasses import dataclass

from botcore.bot.transport import is_valid_update_id
from botcore.modules import module_enabled


@dataclass(frozen=True)
class NoticeCallback:
    callback_id: str
    sender: dict
    data: str


def parse_notice_callback(update: dict) -> NoticeCallback | None:
    query = update.get("callback_query")
    if not isinstance(query, dict):
        return None
    data, message, sender, pk = (query.get(field) for field in ("data", "message", "from", "id"))
    if (
        not isinstance(data, str) or not data.startswith(("pn:", "ns:"))
        or not isinstance(pk, str) or not pk or not isinstance(message, dict)
        or not isinstance(sender, dict) or not is_valid_update_id(sender.get("id")) or sender.get("is_bot") is True
    ):
        return None
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("type") != "private" or chat.get("id") != sender["id"]:
        return None
    return NoticeCallback(pk, sender, data)


def notice_reply(callback: NoticeCallback, bot, telegram_bot_id: int):
    module = "notifications" if callback.data.startswith("ns:") else "private_notices"
    if not module_enabled(module):
        return {"chat_id": callback.sender["id"], "text": "此功能已停用。", "reply_markup": None}
    if callback.data.startswith("ns:"):
        from botcore.private_notices.switches import switches_reply

        return switches_reply(bot, telegram_bot_id, callback.sender["id"], callback.data)
    from botcore.private_notices.menu import callback_reply

    return callback_reply(bot, telegram_bot_id, callback.sender["id"], callback.data)
