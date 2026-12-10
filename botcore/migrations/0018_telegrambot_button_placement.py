from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def ensure_no_keyboard_buttons(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.filter(placement="keyboard").exists():
        raise IrreversibleError("请先导出并移除底部键盘配置，再回退按钮显示位置迁移。")


class Migration(migrations.Migration):

    dependencies = [
        ("botcore", "0017_operation_logs"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="telegrambotbutton",
            name="unique_telegram_bot_button_position",
        ),
        migrations.AddField(
            model_name="telegrambotbutton",
            name="placement",
            field=models.CharField(
                choices=[("inline", "消息按钮"), ("keyboard", "底部键盘")],
                default="inline",
                max_length=8,
            ),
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
            constraint=models.UniqueConstraint(
                fields=("bot", "text"), condition=models.Q(placement="keyboard"),
                name="unique_telegram_bot_keyboard_text",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, ensure_no_keyboard_buttons),
    ]
