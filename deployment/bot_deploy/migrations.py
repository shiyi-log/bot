"""Validate a target's migration graph against the shared deployment database."""

import os
import sys
from pathlib import Path

import django
from django.db import DatabaseError, connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.exceptions import CircularDependencyError, InconsistentMigrationHistory, NodeNotFoundError
from django.db.migrations.executor import MigrationExecutor

from . import online_migrations


def _check(connection: BaseDatabaseWrapper, operation: str) -> int:
    schema_version = online_migrations.schema_version(connection) if operation == "online" else None
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    unknown = executor.loader.applied_migrations.keys() - executor.loader.disk_migrations.keys()
    if operation == "rollback-plan":
        from .compatibility import expansion_status, has_orphaned_expansion

        if unknown:
            status = expansion_status(connection, unknown)
            if status:
                return status
            unknown.clear()
        elif has_orphaned_expansion(connection, executor.loader.applied_migrations):
            return 2
    if unknown or executor.loader.detect_conflicts():
        return 2
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if operation in {"rollback", "rollback-plan"} and plan:
        return 2
    if any(backwards for _, backwards in plan):
        return 2
    if not online_migrations.applied_schema_matches(executor):
        return 2
    if plan and operation in {"plan", "online"}:
        steps = online_migrations.prepare(executor, plan)
        if steps is None:
            return 3
        if operation == "plan":
            return 4
        if schema_version is None or not os.environ.get("BOT_DEPLOY_ROOT"):
            return 1
        online_migrations.execute(executor, steps, schema_version)
    return 0


def main(operation: str) -> int:
    """预检返回 0 无待迁移、2 不兼容、3 需维护、4 可在线扩展、5 单人批次阻止回退，执行失败返回 1。"""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    connection = connections["default"]
    name = connection.settings_dict["NAME"]
    if connection.vendor != "sqlite" or str(name) != os.environ.get("SQLITE_NAME"):
        return 1
    try:
        if operation not in {"plan", "online", "rollback-plan"}:
            return _check(connection, operation)
        if connection.connection is not None or connection.is_in_memory_db():
            return _check(connection, operation)
        # 预检只读，在线执行也不能在文件缺失时创建空库。
        path = Path(name)
        if not path.is_file():
            return 1
        mode = "rw" if operation == "online" else "ro"
        connection.settings_dict["NAME"] = path.absolute().as_uri() + "?mode=" + mode
        try:
            with connection.temporary_connection():
                return _check(connection, operation)
        finally:
            connection.settings_dict["NAME"] = name
    except (CircularDependencyError, InconsistentMigrationHistory, NodeNotFoundError):
        return 2
    except (DatabaseError, OSError):
        return 1


if __name__ == "__main__":
    status = main(sys.argv[1])
    if status == 5:
        print("已有单人通知批次，不能回退到旧版。请保留记录并向前修复。", file=sys.stderr)
    raise SystemExit(status)
