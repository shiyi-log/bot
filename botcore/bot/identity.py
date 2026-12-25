from django.db import transaction

from botcore.bot.transport import TelegramBotIdentity
from botcore.models import TelegramBot


def save_bot_identity(bot: TelegramBot, token: str, identity: TelegramBotIdentity) -> bool:
    """Persist the profile only if its pre-request configuration is still current."""
    if not bot.enabled or bot.resolve_token() != token:
        return False
    telegram_name = identity.name[:128]
    username = (identity.username or "")[:64]
    if (bot.telegram_name, bot.username, bot.telegram_id) == (telegram_name, username, identity.telegram_id):
        return True

    # Guard the write on SQLite too, and leave the configuration timestamp alone.
    # The transaction isolates a unique ID conflict from other database operations.
    with transaction.atomic():
        return bool(TelegramBot.objects.filter(
            pk=bot.pk,
            enabled=True,
            polling_generation=bot.polling_generation,
            token_ciphertext=bot.token_ciphertext,
            token_env_var=bot.token_env_var,
            updated_at=bot.updated_at,
            telegram_name=bot.telegram_name,
            username=bot.username,
            telegram_id=bot.telegram_id,
        ).update(telegram_name=telegram_name, username=username, telegram_id=identity.telegram_id))
