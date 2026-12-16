"""现有商品与旧版写入默认排序为 100，保留同序商品的既有展示次序。"""

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0046_shop_subscriptions'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='shopproduct',
            options={'ordering': ['sort_order', '-id']},
        ),
        migrations.AddField(
            model_name='shopproduct',
            name='sort_order',
            field=models.PositiveIntegerField(
                db_default=100, default=100, validators=[django.core.validators.MaxValueValidator(2147483647)],
                verbose_name='排序',
            ),
        ),
    ]
