import django.db.models.deletion
import django.utils.timezone
import uuid
from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def protect_adjustments(apps, schema_editor):
    database = schema_editor.connection.alias
    orders = apps.get_model("botcore", "ShopBalanceAdjustment").objects.using(database)
    entries = apps.get_model("botcore", "ShopLedgerEntry").objects.using(database)
    if orders.exists() or entries.filter(kind="adjust").exists():
        raise IrreversibleError("已有余额调整单或调账流水，请保留新结构并核对备份，禁止直接回退。")


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0058_shop_cdks'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ShopBalanceAdjustment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('public_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('request_id', models.UUIDField(editable=False, unique=True)),
                ('balance_version', models.CharField(editable=False, max_length=64)),
                ('balance_before_sun', models.PositiveBigIntegerField()),
                ('balance_after_sun', models.PositiveBigIntegerField()),
                ('reason', models.CharField(max_length=200)),
                ('operator_name', models.CharField(max_length=150)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False)),
            ],
            options={
                'ordering': ['-id'],
            },
        ),
        migrations.RemoveConstraint(
            model_name='shopledgerentry',
            name='valid_shop_ledger_entry',
        ),
        migrations.AlterField(
            model_name='operationlog',
            name='resource',
            field=models.CharField(choices=[('bots', '机器人'), ('broadcasts', '消息群发'), ('bot-buttons', '机器人按钮'), ('telegram-accounts', 'Telegram 账号'), ('tron-addresses', 'TRON 地址'), ('shop-products', '商城商品'), ('shop-balances', '余额调整'), ('settings', '运行设置'), ('modules', '模块管理'), ('aws-accounts', 'AWS 账号'), ('lightsail', 'AWS 光帆')], max_length=20),
        ),
        migrations.AlterField(
            model_name='shopledgerentry',
            name='kind',
            field=models.CharField(choices=[('recharge', '充值入账'), ('order', '订单扣账'), ('adjust', '余额调整')], max_length=8),
        ),
        migrations.AddConstraint(
            model_name='shopledgerentry',
            constraint=models.CheckConstraint(condition=models.Q(('currency__in', ['TRX', 'USDT']), models.Q(models.Q(('amount_sun__gt', 0), ('kind', 'recharge'), ('order__isnull', True)), models.Q(('amount_sun__lt', 0), ('kind', 'order'), ('order__isnull', False)), models.Q(('kind', 'adjust'), ('order__isnull', True), models.Q(('amount_sun', 0), _negated=True)), _connector='OR')), name='valid_shop_ledger_entry'),
        ),
        migrations.AddField(
            model_name='shopbalanceadjustment',
            name='ledger',
            field=models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='adjustment', to='botcore.shopledgerentry'),
        ),
        migrations.AddField(
            model_name='shopbalanceadjustment',
            name='operator',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddConstraint(
            model_name='shopbalanceadjustment',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('balance_before_sun', models.F('balance_after_sun')), _negated=True), models.Q(('reason', ''), _negated=True), models.Q(('operator_name', ''), _negated=True)), name='valid_shop_balance_adjustment'),
        ),
        # 回退时必须在删除表、字段或约束前检查，MySQL 的 DDL 无法随事务回滚。
        migrations.RunPython(migrations.RunPython.noop, protect_adjustments),
    ]
