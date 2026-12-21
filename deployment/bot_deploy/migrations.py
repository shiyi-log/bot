"""Validate a target's migration graph against the shared deployment database."""

import os
import sys
from pathlib import Path

import django
from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.exceptions import CircularDependencyError, InconsistentMigrationHistory, NodeNotFoundError
from django.db.migrations.executor import MigrationExecutor


def _check(connection: BaseDatabaseWrapper, operation: str) -> int:
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    unknown = executor.loader.applied_migrations.keys() - executor.loader.disk_migrations.keys()
    if unknown or (operation == "plan" and executor.loader.detect_conflicts()):
        return 2
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if operation == "rollback" and plan:
        return 2
    if any(backwards for _, backwards in plan):
        return 2
    if operation == "plan" and plan:
        return 3
    return 0


def main(operation: str) -> int:
    """只读预检返回 0 表示无迁移，3 表示待正向迁移，2 表示不兼容。"""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    connection = connections["default"]
    name = connection.settings_dict["NAME"]
    if connection.vendor != "sqlite" or str(name) != os.environ["SQLITE_NAME"]:
        return 1
    if operation != "plan":
        return _check(connection, operation)

    try:
        if connection.connection is not None or connection.is_in_memory_db():
            return _check(connection, operation)
        # 独立预检进程只打开已有数据库，文件缺失时不能创建空库。
        path = Path(name)
        if not path.is_file():
            return 1
        connection.settings_dict["NAME"] = path.absolute().as_uri() + "?mode=ro"
        try:
            with connection.temporary_connection():
                return _check(connection, operation)
        finally:
            connection.settings_dict["NAME"] = name
    except (CircularDependencyError, InconsistentMigrationHistory, NodeNotFoundError):
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
