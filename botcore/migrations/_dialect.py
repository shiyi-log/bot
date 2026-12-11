from django.db import migrations


class RunSQLiteAndMySQL(migrations.RunSQL):
    """在两个数据库执行各自的原地变更，并共用迁移状态。"""

    def __init__(self, sql, reverse_sql, *, mysql_sql, mysql_reverse_sql, state_operations):
        super().__init__(sql, reverse_sql, state_operations=state_operations)
        self._mysql = migrations.RunSQL(mysql_sql, mysql_reverse_sql)

    def deconstruct(self):
        name, args, kwargs = super().deconstruct()
        kwargs.update(mysql_sql=self._mysql.sql, mysql_reverse_sql=self._mysql.reverse_sql)
        return name, args, kwargs

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "mysql":
            self._mysql.database_forwards(app_label, schema_editor, from_state, to_state)
        else:
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "mysql":
            self._mysql.database_backwards(app_label, schema_editor, from_state, to_state)
        else:
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class AlterMySQLField(migrations.AlterField):
    """字段结构只在 MySQL 发生变化，SQLite 沿用已有列。"""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "mysql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)
