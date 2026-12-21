"""按历史版本限制托管更新器看到的迁移文件与记录。"""

from unittest.mock import patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder


def bot_graph_before(first_missing):
    """模拟旧发行包，后续迁移也不能留在图中引用已移除的父节点。"""
    load_disk = MigrationLoader.load_disk

    def load_baseline(loader):
        load_disk(loader)
        for app, name in list(loader.disk_migrations):
            if app == "botcore" and name >= first_missing:
                del loader.disk_migrations[app, name]

    return patch.object(MigrationLoader, "load_disk", load_baseline)


def use_0057_history(test):
    """仅供 TestCase 的回滚事务使用，保留 0055–0057 待测的真实结构。"""
    test.enterContext(bot_graph_before("0058"))
    MigrationRecorder(connection).migration_qs.filter(app="botcore", name__gte="0058").delete()


def migrate_bot_schema(test, migration):
    """TransactionTestCase 使用真实旧库，测试结束后恢复所有应用的最新结构。"""
    executor = MigrationExecutor(connection)
    targets = executor.loader.graph.leaf_nodes()
    test.addCleanup(lambda: MigrationExecutor(connection).migrate(targets))
    return executor.migrate([("botcore", migration)]).apps
