import re

from django.db import transaction
from django.utils.text import slugify

from botcore.models import TelegramBot, TelegramBotButton


def clone_bot(
    source: TelegramBot, *, requested_name: str, requested_env_var: str,
) -> TelegramBot:
    """在同一事务内复制欢迎配置、消息按钮和底部键盘。"""
    if not requested_name:
        suffix = " 副本"
        name_limit = TelegramBot._meta.get_field("name").max_length
        requested_name = source.name[:name_limit - len(suffix)] + suffix
    with transaction.atomic():
        clone = TelegramBot.objects.create(
            name=requested_name,
            username="",
            telegram_id=None,
            token_env_var=requested_env_var or _next_clone_env_var(source),
            enabled=False,
            welcome_enabled=source.welcome_enabled,
            welcome_message=source.welcome_message,
            reply_keyboard_visible=source.reply_keyboard_visible,
            inline_buttons_visible=source.inline_buttons_visible,
            clone_enabled=source.clone_enabled,
            cloned_from=source,
        )
        TelegramBotButton.objects.bulk_create([
            TelegramBotButton(
                bot=clone,
                text=button.text,
                callback_text=button.callback_text,
                submenu=button.submenu,
                url=button.url,
                module=button.module,
                placement=button.placement,
                row=button.row,
                position=button.position,
                enabled=button.enabled,
            )
            for button in source.buttons.all()
        ])
    return clone


def _next_clone_env_var(source: TelegramBot) -> str:
    base = slugify(source.name).replace("-", "_").upper() or "BOT"
    base = re.sub(r"[^A-Z0-9_]", "_", base)[:42].strip("_") or "BOT"
    index = 1
    while True:
        candidate = f"{base}_CLONE_{source.pk}_{index}"
        if not TelegramBot.objects.filter(token_env_var=candidate).exists():
            return candidate
        index += 1
