"""两类订单共用人工处理状态，数据库默认值兼容升级期间仍在写入的旧进程。"""

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


HANDLING_CHOICES = [("unhandled", "未处理"), ("processing", "处理中"), ("handled", "已处理")]


def check_handling_rollback(apps, schema_editor):
    for model_name in ("ShopOrder", "ShopRechargeRequest"):
        orders = apps.get_model("botcore", model_name).objects.using(schema_editor.connection.alias)
        if orders.exclude(handling_status="unhandled", handling_version=0).exists():
            raise IrreversibleError("回退会丢失订单人工处理状态或版本，请保留新字段并核对备份。")


class Migration(migrations.Migration):

    dependencies = [("botcore", "0043_price_888_button_presets")]

    operations = [
        migrations.AddField(
            model_name="shoporder",
            name="handling_status",
            field=models.CharField(
                choices=HANDLING_CHOICES, db_default="unhandled", default="unhandled", editable=False, max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="shoporder",
            name="handling_version",
            field=models.PositiveIntegerField(db_default=0, default=0, editable=False),
        ),
        migrations.AddField(
            model_name="shoprechargerequest",
            name="handling_status",
            field=models.CharField(
                choices=HANDLING_CHOICES, db_default="unhandled", default="unhandled", editable=False, max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="shoprechargerequest",
            name="handling_version",
            field=models.PositiveIntegerField(db_default=0, default=0, editable=False),
        ),
        migrations.AddConstraint(
            model_name="shoporder",
            constraint=models.CheckConstraint(
                condition=models.Q(handling_status__in=["unhandled", "processing", "handled"]),
                name="valid_shop_order_handling",
            ),
        ),
        migrations.AddConstraint(
            model_name="shoprechargerequest",
            constraint=models.CheckConstraint(
                condition=models.Q(handling_status__in=["unhandled", "processing", "handled"]),
                name="valid_shop_recharge_handling",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_handling_rollback),
    ]
