from django.db import transaction

from botcore.models import BotSettings
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.providers import parse_tron_api_keys


@transaction.atomic
def update_bot_settings(
    settings_id: int, changes: dict[str, str | int | bool], *, tron_api_key_append: str,
) -> BotSettings:
    selected = BotSettings.objects.filter(pk=settings_id)
    # 先锁定再读取，防止并发追加时用旧密钥列表回写。
    reserve_sqlite_write(selected, "singleton_key")
    settings = selected.select_for_update().get()

    if tron_api_key_append:
        stored_keys = parse_tron_api_keys(settings.tron_api_key)
        merged_keys = parse_tron_api_keys(f"{settings.tron_api_key}\n{tron_api_key_append}")
        if merged_keys != stored_keys:
            changes = {**changes, "tron_api_key": "\n".join(merged_keys)}

    if changes:
        for field, value in changes.items():
            setattr(settings, field, value)
        settings.save(update_fields=[*changes, "updated_at"])
    return settings
