from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("botcore", "0025_shop_accounts_orders_and_recharges")]

    operations = [
        # 旧关系没有区分群聊和私聊，不向这些用户补发首次欢迎。
        migrations.AddField(
            model_name="telegrambotuser",
            name="private_seen",
            field=models.BooleanField(default=True, editable=False),
            preserve_default=False,
        ),
        # 新关系的默认值由 ORM 提供，避免 SQLite 为默认值再重建一次表。
        migrations.SeparateDatabaseAndState(state_operations=[
            migrations.AlterField(
                model_name="telegrambotuser",
                name="private_seen",
                field=models.BooleanField(default=False, editable=False),
            ),
        ]),
    ]
