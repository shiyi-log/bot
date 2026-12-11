import botcore.db_fields
from django.db import migrations, models

from botcore.migrations._dialect import AlterMySQLField


class Migration(migrations.Migration):

    dependencies = [
        ("botcore", "0022_tronaddress_monitoring_generation"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="telegrambotbutton",
            name="unique_enabled_telegram_bot_keyboard_text",
        ),
        migrations.RemoveConstraint(
            model_name="tronalert",
            name="unique_tron_chain_alert",
        ),
        AlterMySQLField(
            model_name="telegrambotbutton",
            name="text",
            field=botcore.db_fields.ExactCharField(max_length=64),
        ),
        AlterMySQLField(
            model_name="tronaddress",
            name="address",
            field=botcore.db_fields.ExactCharField(db_index=True, max_length=34, unique=True),
        ),
        AlterMySQLField(
            model_name="tronalert",
            name="tx_id",
            field=botcore.db_fields.ExactCharField(blank=True, db_index=True, max_length=128),
        ),
        AlterMySQLField(
            model_name="trontransferevent",
            name="contract_address",
            field=botcore.db_fields.ExactCharField(blank=True, max_length=34),
        ),
        AlterMySQLField(
            model_name="trontransferevent",
            name="from_address",
            field=botcore.db_fields.ExactCharField(max_length=34),
        ),
        AlterMySQLField(
            model_name="trontransferevent",
            name="to_address",
            field=botcore.db_fields.ExactCharField(max_length=34),
        ),
        AlterMySQLField(
            model_name="trontransferevent",
            name="tx_id",
            field=botcore.db_fields.ExactCharField(max_length=128),
        ),
        # 仅索引满足条件时的文字或交易编号，其余行使用允许重复的 NULL。
        migrations.AddConstraint(
            model_name="telegrambotbutton",
            constraint=models.UniqueConstraint(
                "bot",
                models.Case(models.When(enabled=True, placement="keyboard", then=models.F("text"))),
                name="unique_enabled_telegram_bot_keyboard_text",
            ),
        ),
        migrations.AddConstraint(
            model_name="tronalert",
            constraint=models.UniqueConstraint(
                "address", "alert_type", "event_index",
                models.Case(models.When(~models.Q(tx_id=""), then=models.F("tx_id"))),
                name="unique_tron_chain_alert",
            ),
        ),
    ]
