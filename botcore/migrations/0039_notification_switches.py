from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_notification_buttons(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.filter(module="notifications").exists():
        raise IrreversibleError("请先备份配置并移除或更换所有通知管理按钮，包括克隆和已停用按钮。")


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0038_bark_notifications'),
    ]

    operations = [
        migrations.AlterField(
            model_name='telegrambotbutton',
            name='module',
            field=models.CharField(
                blank=True, default="", max_length=16,
                choices=[
                    ("menu", "自定义菜单"),
                    ("tron_monitor", "TRON 地址监控"),
                    ("notifications", "通知管理"),
                    ("usdt_price", "实时 U 价"),
                    ("user_id", "查询用户 ID"),
                    ("group_id", "查询群组 ID"),
                    ("channel_id", "查询频道 ID"),
                    ("profile", "个人中心"),
                    ("recharge", "充值"),
                    ("balance", "余额明细"),
                    ("orders", "我的订单"),
                    ("shop", "商城"),
                    ("welcome", "欢迎消息"),
                    ("clone", "机器人克隆"),
                ],
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_notification_buttons),
    ]
