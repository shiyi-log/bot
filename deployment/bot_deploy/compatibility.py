"""旧版只能保留结构、登记历史以及现有数据均兼容的连续扩展。"""

from django.db.backends.base.base import BaseDatabaseWrapper

from .online_migrations import Change

_BASE = ("botcore", "0054_bark_setup_draft_activation")
_RELAY_INDEX = ("botcore", "0055_add_support_relay_index")
_BARK_PREVIEW = ("botcore", "0056_bark_personal_preview")
_SINGLE = ("botcore", "0057_single_recipient")
_EXPANSIONS = {
    _RELAY_INDEX: Change(
        'CREATE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" ("status", "next_attempt_at")',
        "botcore_privatesupporttask", "support_relay_due_idx", index_columns=("status", "next_attempt_at"),
    ),
    _BARK_PREVIEW: Change("", "botcore_barkpersonalnotice", "private_preview", "text"),
    _SINGLE: Change("", "botcore_telegrambroadcast", "private_user_id", "bigint"),
}
_HISTORY = (_BASE, *_EXPANSIONS)


def has_orphaned_expansion(connection: BaseDatabaseWrapper, applied) -> bool:
    """旧图可能完全不认识扩展，迁移记录缺失时仍要检查实际结构。"""
    with connection.cursor() as cursor:
        return any(key not in applied and change.exists(cursor) for key, change in _EXPANSIONS.items())


def _device_can_be_retained(cursor, *, legacy_preview: bool) -> bool:
    # 旧版不会清理临时预览。出现未清理的密文时应先在当前版本完成投递或撤销。
    if legacy_preview:
        cursor.execute("SELECT 1 FROM botcore_barkpersonalnotice WHERE private_preview IS NOT NULL LIMIT 1")
        if cursor.fetchone():
            return False
    # 老程序会无痕完成“关闭 → 开启 → 关闭”。不能让未开启时的详细预选跨越该周期。
    cursor.execute("""
        SELECT 1 FROM botcore_barkbinding b
        JOIN botcore_telegramuser u ON u.id = b.user_id
        JOIN private_notices_noticepreference p ON p.owner_id = u.telegram_id
            AND p.bot_id = b.bot_id AND p.telegram_bot_id = b.telegram_bot_id
        WHERE json_extract(p.rules, '$.bark_pending_device') = b.version OR (
            %s AND b.private_since IS NULL
            AND json_extract(p.rules, '$.bark_content.binding') = b.version
            AND json_extract(p.rules, '$.bark_content.private_since') IS NULL
            AND json_extract(p.rules, '$.bark_content.mode') IN ('summary', 'full')
        )
        LIMIT 1
    """, [legacy_preview])
    return cursor.fetchone() is None


def expansion_status(connection: BaseDatabaseWrapper, unknown: set[tuple[str, str]]) -> int:
    """只认可从 0054 连续登记且无重复的历史，旧版缺失的迁移必须是其连续尾段。"""
    if connection.vendor != "sqlite" or not unknown or not unknown <= _EXPANSIONS.keys():
        return 2
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT app, name FROM django_migrations WHERE app = %s AND name >= %s ORDER BY name", _BASE,
        )
        history = tuple(cursor.fetchall())
        if history != _HISTORY[:len(history)] or unknown != set(history[-len(unknown):]):
            return 2
        for key, change in _EXPANSIONS.items():
            if key in history:
                if not change.matches(cursor):
                    return 2
            elif change.exists(cursor):
                return 2
        if _SINGLE in unknown:
            # 包括已取消或已完成的批次。旧版可能按群发展示或重投，不能改写或清空记录。
            cursor.execute("SELECT 1 FROM botcore_telegrambroadcast WHERE private_user_id IS NOT NULL LIMIT 1")
            if cursor.fetchone():
                return 5
        if not _device_can_be_retained(cursor, legacy_preview=_BARK_PREVIEW in unknown):
            return 2
    return 0


def can_keep_expansion(connection: BaseDatabaseWrapper, unknown: set[tuple[str, str]]) -> bool:
    return expansion_status(connection, unknown) == 0
