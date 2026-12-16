"""验证旧商品、旧版写入和排序迁移回退。"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ProductSortMigrationTests(TransactionTestCase):
    @staticmethod
    def restore_latest():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_old_rows_and_old_writer_default_to_100_and_rollback_preserves_inventory(self):
        self.addCleanup(self.restore_latest)
        previous = [("botcore", "0046_shop_subscriptions")]
        current = [("botcore", "0047_shop_product_sort_order")]
        old = MigrationExecutor(connection).migrate(previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="演示商城")
        legacy = old.get_model("botcore", "ShopProduct").objects
        values = {"bot_id": bot.pk, "price_sun": 3130000, "currency": "USDT", "stock": 8}
        first = legacy.create(name="普通商品", **values)
        products = MigrationExecutor(connection).migrate(current).apps.get_model("botcore", "ShopProduct").objects
        second = legacy.create(name="月卡", subscription_days=30, **values)
        self.assertEqual(list(products.values_list("pk", "sort_order")), [(second.pk, 100), (first.pk, 100)])
        products.filter(pk=first.pk).update(sort_order=0)
        self.assertEqual(list(products.values_list("pk", flat=True)), [first.pk, second.pk])
        before = list(legacy.order_by("pk").values())
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(list(legacy.order_by("pk").values()), before)
