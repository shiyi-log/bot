"""旧应用允许保留的数据库扩展。每个回退例外都要核对历史与实际结构。"""

from django.db.backends.base.base import BaseDatabaseWrapper

from .online_migrations import index_matches

_RELAY_INDEX = ("botcore", "0055_add_support_relay_index")
_BARK_PREVIEW = ("botcore", "0056_bark_personal_preview")
_RELAY_SQL = (
    'CREATE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" '
    '("status", "next_attempt_at")'
)


def has_orphaned_preview(connection: BaseDatabaseWrapper, applied) -> bool:
    """旧图可能完全不认识扩展，迁移记录缺失也必须检查真实列。"""
    if _BARK_PREVIEW in applied:
        return False
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM pragma_table_xinfo(%s) WHERE name = %s COLLATE NOCASE",
            ["botcore_barkpersonalnotice", "private_preview"],
        )
        return cursor.fetchone() is not None


def can_keep_expansion(connection: BaseDatabaseWrapper, unknown: set[tuple[str, str]]) -> bool:
    if connection.vendor != "sqlite" or unknown not in (
        {_RELAY_INDEX}, {_BARK_PREVIEW}, {_RELAY_INDEX, _BARK_PREVIEW},
    ):
        return False
    if has_orphaned_preview(connection, unknown):
        return False
    with connection.cursor() as cursor:
        names = ["0054_bark_setup_draft_activation", _RELAY_INDEX[1]]
        if _BARK_PREVIEW in unknown:
            names.append(_BARK_PREVIEW[1])
        for name in names:
            cursor.execute(
                "SELECT COUNT(*) FROM django_migrations WHERE app = %s AND name = %s", ["botcore", name],
            )
            if cursor.fetchone() != (1,):
                return False
        if _BARK_PREVIEW in unknown:
            cursor.execute(
                'SELECT lower(type), "notnull", dflt_value, pk, hidden '
                'FROM pragma_table_xinfo(%s) WHERE name = %s',
                ["botcore_barkpersonalnotice", "private_preview"],
            )
            if cursor.fetchone() != ("text", 0, None, 0, 0):
                return False
            # 旧版不会清理临时预览。出现未清理的密文时应先在当前版本完成投递或撤销。
            cursor.execute("SELECT 1 FROM botcore_barkpersonalnotice WHERE private_preview IS NOT NULL LIMIT 1")
            if cursor.fetchone():
                return False
            # 老程序会无痕完成“关闭 → 开启 → 关闭”。不能让未开启时的详细预选跨越该周期。
            cursor.execute("""
                SELECT 1 FROM botcore_barkbinding b
                JOIN botcore_telegramuser u ON u.id = b.user_id
                JOIN private_notices_noticepreference p ON p.owner_id = u.telegram_id
                    AND p.bot_id = b.bot_id AND p.telegram_bot_id = b.telegram_bot_id
                WHERE b.private_since IS NULL
                    AND json_extract(p.rules, '$.bark_content.binding') = b.version
                    AND json_extract(p.rules, '$.bark_content.private_since') IS NULL
                    AND json_extract(p.rules, '$.bark_content.mode') IN ('summary', 'full')
                LIMIT 1
            """)
            if cursor.fetchone():
                return False
        return index_matches(
            cursor, "botcore_privatesupporttask", "support_relay_due_idx", _RELAY_SQL, ("status", "next_attempt_at"),
        )
