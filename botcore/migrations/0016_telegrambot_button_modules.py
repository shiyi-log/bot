# 由 Django 5.2.17 生成的按钮模块迁移。

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0015_telegrambot_telegram_name'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambotbutton',
            name='module',
            field=models.CharField(blank=True, choices=[('tron_monitor', 'TRON 地址监控'), ('welcome', '欢迎消息'), ('clone', '机器人克隆')], default='', max_length=16),
        ),
        migrations.AlterField(
            model_name='telegrambotbutton',
            name='url',
            field=models.URLField(blank=True, max_length=500),
        ),
        migrations.CreateModel(
            name='TelegramModuleClone',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_user_id', models.PositiveBigIntegerField()),
                ('clone', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='module_clone_request', to='botcore.telegrambot')),
                ('source', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='module_clone_requests', to='botcore.telegrambot')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('source', 'telegram_user_id'), name='unique_telegram_module_clone_request')],
            },
        ),
    ]
