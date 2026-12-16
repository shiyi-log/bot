"""把每个按钮的回调文案合并到对应的入口回复。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from botcore.models import TelegramBotButton
from botcore.tron.address_lookup import TELEGRAM_TEXT_LIMIT, telegram_text_length

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


def with_callback_text(button: TelegramBotButton, reply: Reply) -> Reply:
    """只处理正常入口，保留实时数据、确认提示、菜单和可复制字段。"""
    return render_callback_text(button.module, button.callback_text, reply)


def render_callback_text(module: str, template: str, reply: Reply) -> Reply:
    """允许发送前取数的回复复用回执保存的文案和实体偏移规则。"""
    template = template.strip()
    if not template:
        return reply
    prefix, placeholder, suffix = template.partition(TelegramBotButton.CALLBACK_CONTENT)
    if not placeholder and module in {
        TelegramBotButton.Module.TRON_MONITOR, TelegramBotButton.Module.WELCOME,
        TelegramBotButton.Module.MENU, TelegramBotButton.Module.PRESET,
    }:
        return {"chat_id": reply["chat_id"], "text": template, "reply_markup": reply["reply_markup"]}
    if not placeholder:
        prefix += "\n\n"
    text = prefix + reply["text"] + suffix
    if telegram_text_length(text) > TELEGRAM_TEXT_LIMIT:
        # 运行时的订单或账本可能变长，宁可使用默认回复，也不截断业务数据。
        return reply
    rendered: Reply = {**reply, "text": text}
    if prefix and reply.get("entities"):
        offset = telegram_text_length(prefix)
        rendered["entities"] = [
            {**entity, "offset": entity["offset"] + offset} for entity in reply["entities"]
        ]
    return rendered
