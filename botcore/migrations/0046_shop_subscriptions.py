"""保留普通商品和订单默认值，订阅使用独立的当前记录和逐单时段快照。"""

import django.core.validators
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_shop_rollback(apps, schema_editor):
    database = schema_editor.connection.alias
    products = apps.get_model("botcore", "ShopProduct").objects.using(database)
    if (
        products.exclude(create_request_id__isnull=True, create_request_digest="", subscription_days=0).exists()
        or apps.get_model("botcore", "ShopQuote").objects.using(database).filter(subscription_days__gt=0).exists()
        or apps.get_model("botcore", "ShopOrder").objects.using(database).filter(subscription_days__gt=0).exists()
        or apps.get_model("botcore", "ShopSubscription").objects.using(database).exists()
    ):
        raise IrreversibleError("回退会丢失商品创建请求或套餐订阅数据，请保留新结构并核对备份。")


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0045_button_presets'),
    ]

    operations = [
        migrations.AddField(
            model_name='shoporder',
            name='subscription_days',
            field=models.PositiveSmallIntegerField(db_default=0, default=0),
        ),
        migrations.AddField(
            model_name='shoporder',
            name='subscription_expires_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shoporder',
            name='subscription_starts_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shopproduct',
            name='create_request_digest',
            field=models.CharField(blank=True, db_default='', default='', editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name='shopproduct',
            name='create_request_id',
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='shopproduct',
            name='subscription_days',
            field=models.PositiveSmallIntegerField(
                db_default=0, default=0, validators=[django.core.validators.MaxValueValidator(3650)],
                verbose_name='每份订阅天数',
            ),
        ),
        migrations.AddField(
            model_name='shopquote',
            name='subscription_days',
            field=models.PositiveSmallIntegerField(db_default=0, default=0),
        ),
        migrations.AlterField(
            model_name='operationlog',
            name='resource',
            field=models.CharField(
                choices=[
                    ('bots', '机器人'), ('bot-buttons', '机器人按钮'), ('telegram-accounts', 'Telegram 账号'),
                    ('tron-addresses', 'TRON 地址'), ('shop-products', '商城商品'), ('settings', '运行设置'),
                ], max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name='shoporder',
            name='created_at',
            field=models.DateTimeField(default=django.utils.timezone.now, editable=False),
        ),
        migrations.AddConstraint(
            model_name='shoporder',
            constraint=models.CheckConstraint(
                condition=models.Q(
                    subscription_days=0, subscription_starts_at__isnull=True, subscription_expires_at__isnull=True,
                ) | models.Q(
                    subscription_days__range=(1, 3650), status="delivered",
                    subscription_starts_at__isnull=False, subscription_expires_at__isnull=False,
                    subscription_starts_at__gte=models.F("delivered_at"),
                    subscription_expires_at__gt=models.F("subscription_starts_at"),
                ),
                name='valid_shop_order_subscription',
            ),
        ),
        migrations.AddConstraint(
            model_name='shopproduct',
            constraint=models.CheckConstraint(condition=models.Q(('subscription_days__lte', 3650)), name='valid_shop_product_days'),
        ),
        migrations.AddConstraint(
            model_name='shopquote',
            constraint=models.CheckConstraint(condition=models.Q(('subscription_days__lte', 3650)), name='valid_shop_quote_days'),
        ),
        migrations.CreateModel(
            name='ShopSubscription',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('starts_at', models.DateTimeField()),
                ('expires_at', models.DateTimeField()),
                ('account', models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT, related_name='subscriptions', to='botcore.shopaccount',
                )),
                ('latest_order', models.OneToOneField(
                    on_delete=django.db.models.deletion.PROTECT, related_name='subscription', to='botcore.shoporder',
                )),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT, related_name='subscriptions', to='botcore.shopproduct',
                )),
            ],
            options={
                'ordering': ['-expires_at', '-pk'],
                'constraints': [
                    models.UniqueConstraint(fields=('account', 'product'), name='unique_shop_subscription'),
                    models.CheckConstraint(
                        condition=models.Q(expires_at__gt=models.F('starts_at')), name='valid_shop_subscription',
                    ),
                ],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, check_shop_rollback),
    ]
