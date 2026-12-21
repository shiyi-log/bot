"""只对明确声明且可以用单条 SQLite DDL 完成的扩展开放在线迁移。"""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep

from django.db import DatabaseError, migrations, models, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.executor import MigrationExecutor

from .schema_lock import open_schema_lock

SCHEMA_WAIT_SECONDS = 0.35
BUSY_TIMEOUT_MS = 250
TRANSACTION_SECONDS = 1

# 只允许不会隐式生成 CHECK、关联表、默认值或索引的内置标量字段。
SCALAR_TYPES = {
    models.BigIntegerField, models.BinaryField, models.BooleanField, models.CharField,
    models.DateField, models.DateTimeField, models.DecimalField, models.DurationField,
    models.FloatField, models.IntegerField, models.SmallIntegerField, models.TextField,
    models.TimeField, models.UUIDField,
}


def _safe_operation(operation) -> bool:
    if type(operation) is migrations.AddIndex:
        index = operation.index
        return (
            type(index) is models.Index and bool(index.name) and bool(index.fields)
            and index.condition is None and not index.expressions and not index.include
            and not index.opclasses and not index.db_tablespace
        )
    if type(operation) is migrations.AddField:
        field = operation.field
        return (
            type(field) in SCALAR_TYPES and field.null is True
            and not field.primary_key and not field.unique and not field.db_index
            and not field.has_default() and not field.has_db_default()
            and not getattr(field, "auto_now", False) and not getattr(field, "auto_now_add", False)
            and not getattr(field, "db_collation", None)
        )
    return False


def is_online_migration(migration: migrations.Migration) -> bool:
    return (
        vars(type(migration)).get("bot_online") is True and migration.atomic is True
        and type(migration).apply is migrations.Migration.apply
        and not migration.replaces and bool(migration.operations)
        and all(_safe_operation(operation) for operation in migration.operations)
    )


def index_matches(cursor, table: str, name: str, sql: str, columns: tuple[str, ...]) -> bool:
    cursor.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = %s AND name = %s",
        [table, name],
    )
    if cursor.fetchone() != (sql,):
        return False
    # SQLite 可能把双引号内不存在的列当成字符串常量，SQL 原文一致也要核对物理列。
    cursor.execute("SELECT name FROM pragma_index_info(%s) ORDER BY seqno", [name])
    return tuple(row[0] for row in cursor) == columns


@dataclass(frozen=True)
class Change:
    sql: str
    table: str
    name: str
    column_type: str | None = None
    index_columns: tuple[str, ...] = ()

    def exists(self, cursor) -> bool:
        if self.index_columns:
            cursor.execute("SELECT 1 FROM sqlite_master WHERE name = %s COLLATE NOCASE", [self.name])
        else:
            cursor.execute(
                "SELECT 1 FROM pragma_table_xinfo(%s) WHERE name = %s COLLATE NOCASE", [self.table, self.name],
            )
        return cursor.fetchone() is not None

    def matches(self, cursor) -> bool:
        if self.index_columns:
            return index_matches(cursor, self.table, self.name, self.sql, self.index_columns)
        cursor.execute(
            'SELECT lower(type), "notnull", dflt_value, pk, hidden FROM pragma_table_xinfo(%s) WHERE name = %s',
            [self.table, self.name],
        )
        return cursor.fetchone() == (self.column_type, 0, None, 0, 0)


def _render(connection, state, migration, operation) -> Change | None:
    model = state.apps.get_model(migration.app_label, operation.model_name)
    if not operation.allow_migrate_model(connection.alias, model):
        return None
    # 仅生成 SQL。SQLite 的编辑器上下文会关闭外键并在退出时扫描全库，
    # 所以这里不进入该上下文，延迟语句和表重建一律交给维护流程。
    editor = connection.schema_editor(collect_sql=True, atomic=False)
    editor.deferred_sql = []
    table = model._meta.db_table
    if type(operation) is migrations.AddIndex:
        editor.add_index(model, operation.index)
        prefix = "CREATE INDEX "
    else:
        field = model._meta.get_field(operation.name)
        if field.db_parameters(connection)["check"] or editor.effective_default(field) is not None:
            return None
        editor.add_field(model, field)
        prefix = f"ALTER TABLE {editor.quote_name(table)} ADD COLUMN "
    if editor.deferred_sql or len(editor.collected_sql) != 1 or not editor.collected_sql[0].startswith(prefix):
        return None
    sql = editor.collected_sql[0].removesuffix(";")
    if type(operation) is migrations.AddIndex:
        columns = tuple(model._meta.get_field(name).column for name, _ in operation.index.fields_orders)
        return Change(sql, table, operation.index.name, index_columns=columns)
    return Change(sql, table, field.column, field.db_type(connection).lower())


def applied_schema_matches(executor: MigrationExecutor) -> bool:
    """复核已记录的在线扩展，后续迁移明确删除或修改的对象不再沿用旧定义。"""
    graph = executor.loader.graph
    applied = executor.loader.applied_migrations.keys() & graph.nodes.keys()
    expansions = [graph.nodes[key] for key in applied if is_online_migration(graph.nodes[key])]
    if not expansions:
        return True
    state = executor.loader.project_state(nodes=list(applied))
    with executor.connection.cursor() as cursor:
        for migration in expansions:
            if executor.recorder.migration_qs.filter(app=migration.app_label, name=migration.name).count() != 1:
                return False
            for operation in migration.operations:
                model = state.models.get((migration.app_label, operation.model_name_lower))
                if model is None:
                    continue
                if type(operation) is migrations.AddIndex:
                    if operation.index not in model.options.get("indexes", []):
                        continue
                else:
                    field = model.fields.get(operation.name)
                    if field is None or field.deconstruct()[1:] != operation.field.deconstruct()[1:]:
                        continue
                change = _render(executor.connection, state, migration, operation)
                if change is None or not change.matches(cursor):
                    return False
    return True


def prepare(executor: MigrationExecutor, plan: list) -> list[tuple[migrations.Migration, list[Change]]] | None:
    """在 Web 请求仍可访问数据库时准备整个计划，不拆分混合迁移。"""
    if not all(is_online_migration(migration) for migration, _ in plan):
        return None
    state = executor.loader.project_state(nodes=list(executor.loader.applied_migrations))
    steps = []
    for migration, _ in plan:
        changes = []
        for operation in migration.operations:
            operation.state_forwards(migration.app_label, state)
            change = _render(executor.connection, state, migration, operation)
            if change is None:
                return None
            changes.append(change)
        steps.append((migration, changes))
    with executor.connection.cursor() as cursor:
        if any(change.exists(cursor) for _, changes in steps for change in changes):
            raise InconsistentMigrationHistory("未记录的在线扩展已存在。")
    return steps


@contextmanager
def _schema_lock(root: Path):
    with open_schema_lock(root, admission=True) as admission, open_schema_lock(root) as lock:
        deadline = monotonic() + SCHEMA_WAIT_SECONDS
        for resource in (admission, lock):
            while True:
                try:
                    fcntl.flock(resource, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic() >= deadline:
                        raise TimeoutError("数据库仍有在途请求。") from None
                    sleep(0.005)
        yield


@contextmanager
def _bounded_transaction(connection: BaseDatabaseWrapper):
    deadline = monotonic() + TRANSACTION_SECONDS
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA busy_timeout")
        old_timeout = cursor.fetchone()[0]
        old_mode = connection.transaction_mode
        try:
            cursor.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            connection.transaction_mode = "IMMEDIATE"
            with transaction.atomic(using=connection.alias, durable=True):
                connection.connection.set_progress_handler(lambda: monotonic() >= deadline, 1000)
                try:
                    yield cursor
                    remaining_ms = int((deadline - monotonic()) * 1000)
                    if remaining_ms <= 0:
                        raise TimeoutError("数据库在线迁移超时。")
                    cursor.execute(f"PRAGMA busy_timeout = {min(remaining_ms, BUSY_TIMEOUT_MS)}")
                finally:
                    # 回滚本身不能再被超时回调打断。
                    connection.connection.set_progress_handler(None, 0)
        finally:
            connection.transaction_mode = old_mode
            cursor.execute(f"PRAGMA busy_timeout = {old_timeout}")


def schema_version(connection: BaseDatabaseWrapper) -> int:
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA schema_version")
        return cursor.fetchone()[0]


def _history_matches(executor: MigrationExecutor, expected: set[tuple[str, str]]) -> bool:
    records = list(executor.recorder.migration_qs.values_list("app", "name"))
    return len(records) == len(expected) and set(records) == expected


def execute(executor: MigrationExecutor, steps: list[tuple[migrations.Migration, list[Change]]], version: int) -> None:
    """DDL 与迁移记录共用一个事务，失败后允许重新预检并重试。"""
    expected = set(executor.loader.applied_migrations)
    with _schema_lock(Path(os.environ["BOT_DEPLOY_ROOT"])), _bounded_transaction(executor.connection) as cursor:
        if schema_version(executor.connection) != version:
            raise DatabaseError("锁定前数据库结构发生变化。")
        if not executor.recorder.has_table() or not _history_matches(executor, expected):
            raise DatabaseError("锁定前迁移历史发生变化。")
        for migration, changes in steps:
            for change in changes:
                cursor.execute(change.sql)
                if not change.matches(cursor):
                    raise DatabaseError("在线迁移后的数据库结构不一致。")
            executor.record_migration(migration)
            expected.add((migration.app_label, migration.name))
        if not _history_matches(executor, expected):
            raise DatabaseError("在线迁移记录不一致。")
