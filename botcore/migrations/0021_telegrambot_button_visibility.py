from django.db import migrations, models

from botcore.migrations._dialect import RunSQLiteAndMySQL


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0020_telegrambot_button_placement"),
    ]

    operations = [
        # 原地新增列，避免 SQLite 重建机器人表时丢失旧版留下的兼容列。
        RunSQLiteAndMySQL(
            [
                'ALTER TABLE "botcore_telegrambot" ADD COLUMN "reply_keyboard_visible" bool DEFAULT TRUE NOT NULL',
                'ALTER TABLE "botcore_telegrambot" ADD COLUMN "inline_buttons_visible" bool DEFAULT TRUE NOT NULL',
            ],
            reverse_sql=[
                'ALTER TABLE "botcore_telegrambot" DROP COLUMN "inline_buttons_visible"',
                'ALTER TABLE "botcore_telegrambot" DROP COLUMN "reply_keyboard_visible"',
            ],
            # MySQL 的 DDL 不随外层事务回滚。两个字段在一条 ALTER 语句中变更。
            mysql_sql=(
                "ALTER TABLE `botcore_telegrambot` "
                "ADD COLUMN `reply_keyboard_visible` bool DEFAULT TRUE NOT NULL, "
                "ADD COLUMN `inline_buttons_visible` bool DEFAULT TRUE NOT NULL"
            ),
            mysql_reverse_sql=(
                "ALTER TABLE `botcore_telegrambot` "
                "DROP COLUMN `inline_buttons_visible`, DROP COLUMN `reply_keyboard_visible`"
            ),
            state_operations=[
                migrations.AddField(
                    model_name="telegrambot",
                    name="reply_keyboard_visible",
                    field=models.BooleanField(default=True, db_default=True),
                ),
                migrations.AddField(
                    model_name="telegrambot",
                    name="inline_buttons_visible",
                    field=models.BooleanField(default=True, db_default=True),
                ),
            ],
        ),
    ]
