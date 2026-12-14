from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_id_query_rollback(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.filter(module__in=("user_id", "group_id", "channel_id")).exists():
        raise IrreversibleError(
            "旧版无法识别用户、群组和频道 ID 查询按钮。请先备份配置，在新版后台将所有机器人的"
            "这些按钮（含已停用的按钮）改为旧版支持的模块或删除，再重试回退。"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0034_automatic_recharge"),
    ]

    operations = [
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="module",
            field=models.CharField(
                blank=True,
                choices=[
                    ("tron_monitor", "TRON 地址监控"),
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
                default="",
                max_length=16,
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_id_query_rollback),
    ]
