from botcore.middleware.base import Handler, MessageContext


def keyboard_middleware(context: MessageContext, next_handler: Handler) -> None:
    """处理没有匹配到命令的底部键盘消息。"""
    from botcore.bot.button_modules import keyboard_button_replies

    message = context.message
    text = message.message.get("text")
    if message.command is None and isinstance(text, str):
        context.replies.extend(keyboard_button_replies(text, context.bot, message.sender, message.chat))
    next_handler(context)
