# 由 Django 5.2.17 于 2026-12-04 06:18 生成。

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0012_tronaddress_permission_snapshot_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambot',
            name='token_ciphertext',
            field=models.TextField(blank=True, editable=False),
        ),
        migrations.AlterField(
            model_name='telegrambot',
            name='token_env_var',
            field=models.CharField(blank=True, max_length=64, null=True, unique=True),
        ),
    ]
