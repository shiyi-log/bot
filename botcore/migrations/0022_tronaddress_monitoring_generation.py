from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0021_telegrambot_button_visibility"),
    ]

    operations = [
        # 原地新增列，保留地址表的编号序列及已有外键关联。
        migrations.RunSQL(
            'ALTER TABLE "botcore_tronaddress" ADD COLUMN "monitoring_generation" '
            'integer unsigned NOT NULL DEFAULT 0 CHECK ("monitoring_generation" >= 0)',
            reverse_sql='ALTER TABLE "botcore_tronaddress" DROP COLUMN "monitoring_generation"',
            state_operations=[
                migrations.AddField(
                    model_name="tronaddress",
                    name="monitoring_generation",
                    field=models.PositiveIntegerField(default=0, db_default=0, editable=False),
                ),
            ],
        ),
    ]
