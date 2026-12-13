"""商城、钱包和订单的私聊分页与消息格式。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from botcore.tron.address_lookup import telegram_text_length

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


PAGE_SIZE = 6
MAX_PAGE = 9999
MISSING_IDENTITY = "暂未确认机器人的 Telegram 身份，请稍后重试。"


def product_label(value: str) -> str:
    printable = "".join(char if char.isprintable() else " " for char in value)
    return " ".join(printable.split()) or "未命名商品"


def read_page(queryset, page: int) -> tuple[list, bool]:
    start = (page - 1) * PAGE_SIZE
    entries = list(queryset[start:start + PAGE_SIZE + 1])
    return entries[:PAGE_SIZE], len(entries) > PAGE_SIZE


def menu_reply(
    chat_id: int, text: str, rows: list[list[dict[str, str]]] | None = None, *, codes: tuple[str, ...] = (),
) -> Reply:
    """用原文实体标出可复制内容，不让动态文本参与标记语言解析。"""
    reply: Reply = {"chat_id": chat_id, "text": text, "reply_markup": {"inline_keyboard": rows} if rows else None}
    entities = []
    start = 0
    for code in codes:
        index = text.find(code, start)
        if index >= 0 and code:
            entities.append({
                "type": "code", "offset": telegram_text_length(text[:index]), "length": telegram_text_length(code),
            })
            start = index + len(code)
    if entities:
        reply["entities"] = entities
    return reply
