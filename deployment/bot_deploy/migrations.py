"""Validate a target's migration graph against the shared deployment database."""

import os
import sys

import django
from django.db import connections
from django.db.migrations.executor import MigrationExecutor


def main(operation: str) -> int:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    connection = connections["default"]
    if connection.vendor != "sqlite" or str(connection.settings_dict["NAME"]) != os.environ["SQLITE_NAME"]:
        return 1
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    unknown = executor.loader.applied_migrations.keys() - executor.loader.disk_migrations.keys()
    if unknown:
        return 2
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if operation == "rollback" and plan:
        return 2
    if any(backwards for _, backwards in plan):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
