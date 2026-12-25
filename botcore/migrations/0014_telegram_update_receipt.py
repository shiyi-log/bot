# 由 Django 5.2.17 于 2026-12-05 16:16 生成。

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0013_telegrambot_managed_token'),
    ]

    operations = [
        migrations.CreateModel(
            name='TelegramUpdateReceipt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField(default=0)),
                ('update_id', models.PositiveBigIntegerField()),
                ('pending_replies', models.JSONField(default=list)),
                ('send_lease_id', models.UUIDField(null=True)),
                ('send_lease_until', models.DateTimeField(null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='update_receipts', to='botcore.telegrambot')),
            ],
            options={
                'indexes': [models.Index(fields=['bot', 'created_at'], name='tg_update_bot_created_idx')],
                'constraints': [models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'update_id'), name='unique_telegram_update_in_bot_stream')],
            },
        ),
    ]
