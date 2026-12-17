"""登记两种 USDT 告警类型，不回填或改写历史记录。"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0048_shop_product_layout'),
    ]

    operations = [
        migrations.AlterField(
            model_name='tronalert',
            name='alert_type',
            field=models.CharField(
                choices=[
                    ('resource_changed', 'Resource changed'), ('authorization_changed', 'Authorization changed'),
                    ('permission_changed', 'Permission changed'), ('trc10_transfer', 'TRC10 transfer'),
                    ('usdt_freeze_proposed', 'USDT 冻结提案'), ('usdt_frozen', 'USDT 已冻结'),
                ],
                db_index=True, max_length=32,
            ),
        ),
    ]
