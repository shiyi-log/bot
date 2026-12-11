from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.recorder import MigrationRecorder


LEGACY_PLACEMENT_MIGRATION = "0018_telegrambot_button_placement"
OLD_KEYBOARD_TEXT = models.UniqueConstraint(
    fields=("bot", "text"),
    condition=models.Q(placement="keyboard"),
    name="unique_telegram_bot_keyboard_text",
)
ENABLED_KEYBOARD_TEXT = models.UniqueConstraint(
    fields=("bot", "text"),
    condition=models.Q(placement="keyboard", enabled=True),
    name="unique_enabled_telegram_bot_keyboard_text",
)


class AdoptKeyboardPlacement(migrations.SeparateDatabaseAndState):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        connection = schema_editor.connection
        recorder = MigrationRecorder(connection)
        legacy_migration = (app_label, LEGACY_PLACEMENT_MIGRATION)
        if legacy_migration not in recorder.applied_migrations():
            super().database_forwards(app_label, schema_editor, from_state, to_state)
            return

        # 旧分支已建立显示位置与坐标约束，重跑 AddField 会覆盖已有键盘位置。
        button = to_state.apps.get_model(app_label, "TelegramBotButton")
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(cursor, button._meta.db_table)
        if not {"unique_telegram_bot_button_slot", OLD_KEYBOARD_TEXT.name} <= constraints.keys():
            raise RuntimeError("旧版底部键盘迁移记录与数据库结构不一致，请核对数据库备份。")

        schema_editor.add_constraint(button, ENABLED_KEYBOARD_TEXT)
        schema_editor.remove_constraint(button, OLD_KEYBOARD_TEXT)
        recorder.record_unapplied(*legacy_migration)


def ensure_no_keyboard_buttons(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.filter(placement="keyboard").exists():
        raise IrreversibleError("请先导出并移除底部键盘配置，再回退按钮显示位置迁移。")


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0019_private_support"),
    ]

    placement_operations = [
        migrations.AddField(
            model_name="telegrambotbutton",
            name="placement",
            field=models.CharField(
                choices=[("inline", "消息按钮"), ("keyboard", "底部键盘")],
                default="inline",
                max_length=8,
            ),
        ),
        migrations.RemoveConstraint(
            model_name="telegrambotbutton",
            name="unique_telegram_bot_button_position",
        ),
        migrations.AddConstraint(
            model_name="telegrambotbutton",
            constraint=models.UniqueConstraint(
                fields=("bot", "placement", "row", "position"),
                name="unique_telegram_bot_button_slot",
            ),
        ),
        migrations.AddConstraint(
            model_name="telegrambotbutton",
            constraint=ENABLED_KEYBOARD_TEXT,
        ),
    ]

    operations = [
        AdoptKeyboardPlacement(database_operations=placement_operations, state_operations=placement_operations),
        migrations.RunPython(migrations.RunPython.noop, ensure_no_keyboard_buttons),
    ]
