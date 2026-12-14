import re
from collections import defaultdict, deque

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.text import slugify

from botcore.models import TelegramBot, TelegramBotButton
from botcore.tron.persistence import reserve_sqlite_write


def lock_button_bots(*bot_ids: int) -> set[int]:
    """同一机器人下的层级变动串行执行，移交时按主键顺序锁定双方。"""
    bots = TelegramBot.objects.filter(pk__in=bot_ids).order_by("pk")
    reserve_sqlite_write(bots, "updated_at")
    return set(bots.select_for_update().values_list("pk", flat=True))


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
        _clone_buttons(source, clone)
    return clone


def _clone_buttons(source: TelegramBot, clone: TelegramBot) -> None:
    """按父子关系复制同一次查询的结果，允许父按钮建得比子按钮晚。"""
    children = defaultdict(list)
    for button in source.buttons.all():
        children[button.parent_id].append(button)

    pending = deque([(None, None)])
    leaves = []
    while pending:
        source_id, clone_id = pending.popleft()
        for button in children.pop(source_id, []):
            copied = TelegramBotButton(
                bot=clone, parent_id=clone_id,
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
            if button.pk in children:
                # MySQL 批量创建不返回主键。仅需为有子项的按钮单独取回新主键。
                copied.save(force_insert=True)
                pending.append((button.pk, copied.pk))
            else:
                leaves.append(copied)
    if children:
        raise ValidationError({"parent": "原机器人的按钮层级不完整，请修复后再克隆。"})
    TelegramBotButton.objects.bulk_create(leaves)


def _next_clone_env_var(source: TelegramBot) -> str:
    base = slugify(source.name).replace("-", "_").upper() or "BOT"
    base = re.sub(r"[^A-Z0-9_]", "_", base)[:42].strip("_") or "BOT"
    index = 1
    while True:
        candidate = f"{base}_CLONE_{source.pk}_{index}"
        if not TelegramBot.objects.filter(token_env_var=candidate).exists():
            return candidate
        index += 1
