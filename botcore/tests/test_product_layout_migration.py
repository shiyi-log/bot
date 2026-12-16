"""商品行列迁移保留各机器人原有的 Telegram 商品顺序。"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ProductLayoutMigrationTests(TransactionTestCase):
    @staticmethod
    def restore_latest():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_old_priorities_become_distinct_rows_per_bot(self):
        self.addCleanup(self.restore_latest)
        previous = [("botcore", "0047_shop_product_sort_order")]
        current = [("botcore", "0048_shop_product_layout")]
        old = MigrationExecutor(connection).migrate(previous).apps
        bots = old.get_model("botcore", "TelegramBot").objects
        products = old.get_model("botcore", "ShopProduct").objects
        first = bots.create(name="商城一")
        other = bots.create(name="商城二")
        products.bulk_create([
            products.model(
                bot_id=first.pk, name=f"商品{i}", sort_order=i % 3, price_sun=1200,
                stock=i, currency="TRX", enabled=bool(i % 2), subscription_days=7 if i % 3 else 0,
            ) for i in range(502)
        ])
        products.create(bot_id=other.pk, name="独立", sort_order=0, currency="TRX", price_sun=1)
        original = list(products.order_by("pk").values())
        expected = list(products.filter(bot_id=first.pk).order_by("sort_order", "pk").values_list("pk", flat=True))
        new = MigrationExecutor(connection).migrate(current).apps.get_model("botcore", "ShopProduct").objects
        self.assertEqual(
            list(new.filter(bot_id=first.pk).values_list("pk", "row", "position")),
            [(pk, index, 1) for index, pk in enumerate(expected, 1)],
        )
        self.assertEqual(new.filter(bot_id=other.pk).values_list("row", "position").get(), (1, 1))
        self.assertEqual(list(products.order_by("pk").values()), original)
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(list(products.order_by("pk").values()), original)
