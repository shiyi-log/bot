from django.db import models
from django.db.models.lookups import IContains


def restrict_button_parent(collector, field, sub_objs, using):
    """保留 RESTRICT 的子项保护，避免添加按钮表依赖自身的排序环，确保先删按钮再删机器人。"""
    collector.add_restricted_objects(field, sub_objs)


class ExactCharField(models.CharField):
    """在 MySQL 保留标识和按钮文字的精确比较。"""

    def db_parameters(self, connection):
        parameters = super().db_parameters(connection)
        if connection.vendor == "mysql":
            parameters["collation"] = "utf8mb4_0900_bin"
        return parameters


@ExactCharField.register_lookup
class ExactCharFieldIContains(IContains):
    def process_lhs(self, compiler, connection, lhs=None):
        sql, params = super().process_lhs(compiler, connection, lhs)
        if connection.vendor == "mysql":
            # 列的精确匹配区分大小写，后台的模糊搜索继续忽略大小写。
            sql = f"{sql} COLLATE utf8mb4_0900_as_ci"
        return sql, params
