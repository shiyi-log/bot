from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.models.functions import Coalesce

from botcore.db_fields import restrict_button_parent


def check_button_rollback(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.filter(models.Q(parent__isnull=False) | models.Q(module="menu")).exists():
        raise IrreversibleError(
            "旧版不支持多级按钮和自定义菜单。请先备份，将所有按钮（含停用项）移到 /start 并调整冲突的行列，"
            "将自定义菜单更换为旧版模块或删除，再重试回退。"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0036_default_resource_thresholds"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegrambotbutton",
            name="parent",
            field=models.ForeignKey(
                blank=True, db_constraint=False, null=True, on_delete=restrict_button_parent, related_name="children",
                to="botcore.telegrambotbutton", verbose_name="上级键盘或按钮",
            ),
        ),
        migrations.AddField(
            model_name="telegrambotuser",
            name="keyboard_parent_id",
            field=models.PositiveBigIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="module",
            field=models.CharField(
                blank=True,
                choices=[
                    ("menu", "自定义菜单"),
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
                default="", max_length=16,
            ),
        ),
        migrations.AddConstraint(
            model_name="telegrambotbutton",
            constraint=models.UniqueConstraint(
                "bot", Coalesce("parent", 0, output_field=models.BigIntegerField()), "placement", "row", "position",
                name="unique_telegram_bot_menu_slot",
                violation_error_message="同一上级下该显示位置的行列已被使用。",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="telegrambotbutton",
            name="unique_telegram_bot_button_slot",
        ),
        migrations.RunPython(migrations.RunPython.noop, check_button_rollback),
    ]
