"""在命令与欢迎消息规划之前分派有回执的私聊更新。"""

from botcore.bot.private_support import private_message_replies
from botcore.middleware.base import Handler, MessageContext


def private_support_middleware(context: MessageContext, next_handler: Handler) -> None:
    """处理客服、监听输入或实时查询，继续分派未处理的消息。"""
    if context.update_id is not None and context.user is not None:
        replies = private_message_replies(
            context.message, context.bot, context.telegram_bot_id, context.update_id, context.user,
        )
        if replies is not None:
            context.replies.extend(replies)
            return
    next_handler(context)
