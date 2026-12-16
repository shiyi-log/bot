"""按原私聊商城次序为每个机器人分配商品坐标，每件商品独占一行。"""

import django.core.validators
from django.db import migrations, models


def assign_product_rows(apps, schema_editor):
    products = apps.get_model("botcore", "ShopProduct").objects.using(schema_editor.connection.alias)
    batch = []
    previous_bot = None
    for item in products.only("pk", "bot_id").order_by("bot_id", "sort_order", "pk").iterator(chunk_size=500):
        if item.bot_id != previous_bot:
            previous_bot = item.bot_id
            row = 0
        row += 1
        item.row = row
        batch.append(item)
        if len(batch) == 500:
            products.bulk_update(batch, ["row"])
            batch.clear()
    if batch:
        products.bulk_update(batch, ["row"])


class Migration(migrations.Migration):
    dependencies = [("botcore", "0047_shop_product_sort_order")]

    operations = [
        migrations.AddField(
            model_name="shopproduct", name="row",
            field=models.PositiveIntegerField(null=True, verbose_name="行号"),
        ),
        migrations.AddField(
            model_name="shopproduct", name="position",
            field=models.PositiveSmallIntegerField(
                default=1, verbose_name="列号",
                validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(8)],
            ),
        ),
        migrations.RunPython(assign_product_rows, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="shopproduct", name="row",
            field=models.PositiveIntegerField(
                verbose_name="行号",
                validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(2147483647)],
            ),
        ),
        migrations.AlterModelOptions(name="shopproduct", options={"ordering": ["row", "position", "-id"]}),
        migrations.AddConstraint(
            model_name="shopproduct",
            constraint=models.UniqueConstraint(
                fields=["bot", "row", "position"], name="unique_shop_product_slot",
                violation_error_message="该机器人的商品行列已被占用。",
            ),
        ),
        migrations.AddConstraint(
            model_name="shopproduct",
            constraint=models.CheckConstraint(
                condition=models.Q(row__range=(1, 2147483647), position__range=(1, 8)), name="valid_shop_product_slot",
            ),
        ),
    ]
