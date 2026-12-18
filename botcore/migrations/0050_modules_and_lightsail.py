from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0049_usdt_freeze_alerts'),
    ]

    operations = [
        migrations.CreateModel(
            name='LightsailAccount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=80, unique=True)),
                ('region', models.CharField(max_length=40)),
                ('enabled', models.BooleanField(default=True)),
                ('access_key_ciphertext', models.TextField(editable=False)),
                ('secret_key_ciphertext', models.TextField(editable=False)),
                ('access_key_hint', models.CharField(editable=False, max_length=8)),
                ('version', models.PositiveBigIntegerField(default=1)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name='LightsailOperation',
            fields=[
                ('request_id', models.UUIDField(primary_key=True, serialize=False)),
                ('fingerprint', models.CharField(max_length=64)),
                ('active_target', models.CharField(max_length=64, null=True, unique=True)),
                ('reserved_until', models.DateTimeField()),
                ('operation_id', models.CharField(blank=True, max_length=128)),
                ('status', models.CharField(blank=True, max_length=32)),
            ],
        ),
        migrations.CreateModel(
            name='ModuleSwitch',
            fields=[
                ('key', models.CharField(max_length=40, primary_key=True, serialize=False)),
                ('enabled', models.BooleanField()),
                ('version', models.PositiveBigIntegerField(default=1)),
            ],
        ),
        migrations.AlterField(
            model_name='operationlog',
            name='action',
            field=models.CharField(choices=[('create', '创建'), ('update', '更新'), ('delete', '删除'), ('clone', '克隆'), ('login_start', '发起登录'), ('login_code', '提交验证码'), ('login_password', '提交二级密码'), ('check', '检查'), ('instance_action', '实例操作'), ('update_settings', '更新设置')], max_length=20),
        ),
        migrations.AlterField(
            model_name='operationlog',
            name='resource',
            field=models.CharField(choices=[('bots', '机器人'), ('bot-buttons', '机器人按钮'), ('telegram-accounts', 'Telegram 账号'), ('tron-addresses', 'TRON 地址'), ('shop-products', '商城商品'), ('settings', '运行设置'), ('modules', '模块管理'), ('aws-accounts', 'AWS 账号'), ('lightsail', 'AWS 光帆')], max_length=20),
        ),
    ]
