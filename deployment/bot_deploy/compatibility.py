"""旧应用允许保留的数据库扩展。每个回退例外都要核对历史与实际结构。"""

from django.db.backends.base.base import BaseDatabaseWrapper

from .online_migrations import index_matches

_RELAY_INDEX = ("botcore", "0055_add_support_relay_index")
_RELAY_SQL = (
    'CREATE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" '
    '("status", "next_attempt_at")'
)


def can_keep_expansion(connection: BaseDatabaseWrapper, unknown: set[tuple[str, str]]) -> bool:
    if connection.vendor != "sqlite" or unknown != {_RELAY_INDEX}:
        return False
    with connection.cursor() as cursor:
        for name in ("0054_bark_setup_draft_activation", _RELAY_INDEX[1]):
            cursor.execute(
                "SELECT COUNT(*) FROM django_migrations WHERE app = %s AND name = %s", ["botcore", name],
            )
            if cursor.fetchone() != (1,):
                return False
        return index_matches(
            cursor, "botcore_privatesupporttask", "support_relay_due_idx", _RELAY_SQL, ("status", "next_attempt_at"),
        )
