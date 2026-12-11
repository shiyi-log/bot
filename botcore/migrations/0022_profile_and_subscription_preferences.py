from django.db import migrations, models


def disable_profile_buttons(apps, schema_editor):
    # 旧版将未知的底部键盘模块交给克隆分派，回退时必须先停用个人中心按钮。
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    buttons.filter(module="profile", enabled=True).update(enabled=False)


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0021_telegrambot_button_visibility"),
    ]

    operations = [
        migrations.AddField(
            model_name="tronsubscription",
            name="incoming_only",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="tronsubscription",
            name="remark",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="module",
            field=models.CharField(
                blank=True,
                choices=[("tron_monitor", "TRON 地址监控"), ("profile", "个人中心"),
                         ("welcome", "欢迎消息"), ("clone", "机器人克隆")],
                default="",
                max_length=16,
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, disable_profile_buttons),
    ]
