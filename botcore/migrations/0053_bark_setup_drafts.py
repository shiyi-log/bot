import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("botcore", "0052_merge_freeze_sources_and_broadcasts")]

    operations = [
        migrations.CreateModel(
            name="BarkSetupDraft",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("telegram_bot_id", models.PositiveBigIntegerField()),
                ("revision", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("expires_at", models.DateTimeField(db_index=True)),
                (
                    "bot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="bark_setup_drafts",
                        to="botcore.telegrambot",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="bark_setup_drafts",
                        to="botcore.telegramuser",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("bot", "telegram_bot_id", "user"), name="unique_bark_setup_draft_owner",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("telegram_bot_id__gt", 0)), name="valid_bark_setup_bot_identity",
                    ),
                ],
            },
        ),
    ]
