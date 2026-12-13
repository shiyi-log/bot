from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_submenu_before_rollback(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.exclude(submenu={}).exists():
        raise IrreversibleError(
            "旧版不支持自定义二级按钮。请先备份并恢复全部二级按钮预设（含已停用按钮），再重试回退。"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0030_telegram_bot_directory"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegrambotbutton",
            name="submenu",
            field=models.JSONField(blank=True, db_default={}, default=dict, verbose_name="二级按钮"),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_submenu_before_rollback),
    ]
