# 由 Django 5.2.17 生成。

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0016_telegrambot_button_modules'),
    ]

    operations = [
        migrations.CreateModel(
            name='OperationLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('resource', models.CharField(choices=[
                    ('bots', '机器人'),
                    ('bot-buttons', '机器人按钮'),
                    ('telegram-accounts', 'Telegram 账号'),
                    ('tron-addresses', 'TRON 地址'),
                    ('settings', '运行设置'),
                ], max_length=20)),
                ('action', models.CharField(choices=[
                    ('create', '创建'),
                    ('update', '更新'),
                    ('delete', '删除'),
                    ('clone', '克隆'),
                    ('login_start', '发起登录'),
                    ('login_code', '提交验证码'),
                    ('login_password', '提交二级密码'),
                    ('check', '检查'),
                    ('update_settings', '更新设置'),
                ], max_length=20)),
                ('status_code', models.PositiveSmallIntegerField()),
                ('duration_ms', models.PositiveIntegerField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'ordering': ['-id'],
            },
        ),
        migrations.CreateModel(
            name='OperationLogSettings',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ('operation_log_enabled', models.BooleanField(default=True)),
                ('tron_scan_log_enabled', models.BooleanField(default=True)),
            ],
            options={
                'constraints': [
                    models.CheckConstraint(condition=models.Q(id=1), name='operation_log_settings_singleton'),
                ],
            },
        ),
    ]
