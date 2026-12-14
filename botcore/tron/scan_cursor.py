"""维护主网扫块游标及其独立的恢复标记。"""

from typing import Any

from django.utils import timezone

from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable


CURSOR_LOST = "TRON Redis 扫块游标丢失或重置，请先恢复存储。"
CURSOR_ESTABLISHED = "mainnet_cursor_established"
RECHARGE_CURSOR = "shop_solid"
_BEFORE_GENESIS = -1


def skip_recharge_backlog(txn: TronRedisTransaction, target: int) -> None:
    """和主扫跳转一起提交，阻止固化补扫重新读取已经交给人工核对的区间。"""
    cursor = txn.get("cursor", RECHARGE_CURSOR)
    if cursor is not None:
        first = cursor.get("next_block")
        if type(first) is not int or first < 1:
            raise TronRedisUnavailable("充值固化区块游标无效。")
        if first >= target:
            return
    # 等目标块固化后仍需检查它。清除旧定位范围，同时让进行中的旧扫描放弃提交。
    txn.put("cursor", RECHARGE_CURSOR, {
        "next_block": target, "block_timestamp": None, "skipped_to": target,
    })


def is_scan_cursor_established(cursor: dict[str, Any]) -> bool:
    """判断持久游标是否已选定下一待扫高度。

    next_block 大于零，或 last_scanned_block 为尚未处理区块的哨兵 -1 时返回 True。
    旧版的全零默认游标返回 False。调用方提供包含这两个整数字段的记录。
    """
    return cursor["next_block"] > 0 or cursor["last_scanned_block"] == _BEFORE_GENESIS


def last_committed_height(cursor: dict[str, Any] | None) -> int | None:
    """读取已提交高度，忽略初始游标中代表尚未提交的值。"""
    if cursor is None:
        return None
    height = cursor["last_scanned_block"]
    if height > 0 or (height == 0 and cursor["next_block"] == 1):
        return height
    return None


def verify_established_scan_cursor(
    txn: TronRedisTransaction, initialized: dict[str, Any],
) -> dict[str, Any] | None:
    current = txn.get("cursor", "mainnet")
    if current is None or not is_scan_cursor_established(current):
        if initialized.get(CURSOR_ESTABLISHED):
            raise TronRedisUnavailable(CURSOR_LOST)
        return None

    # 升级旧命名空间时，先确认游标还在，再写入独立标记。
    if not initialized.get(CURSOR_ESTABLISHED):
        txn.put("meta", "initialized", {**initialized, CURSOR_ESTABLISHED: True})
    return current


def load_scan_cursor(store: TronRedisStore, first_block: int) -> dict[str, Any]:
    """先保存起扫高度，首次读块失败后仍可按持久游标计算积压。"""
    cursor = store.get("cursor", "mainnet")
    if cursor is not None and is_scan_cursor_established(cursor):
        initialized = store.get("meta", "initialized")
        if initialized and initialized.get(CURSOR_ESTABLISHED):
            return cursor

    def initialize(txn: TronRedisTransaction) -> dict[str, Any]:
        initialized = txn.get("meta", "initialized")
        if not initialized:
            raise TronRedisUnavailable("TRON Redis 持久存储尚未初始化。")
        current = verify_established_scan_cursor(txn, initialized)
        if current is not None:
            return current
        # 高度 0 或 1 使用哨兵，以区分已选定的起点、旧全零游标和已处理的创世块。
        initial = {
            "next_block": first_block,
            "last_scanned_block": _BEFORE_GENESIS if first_block <= 1 else 0,
            "updated_at": timezone.now().isoformat(),
        }
        txn.put("cursor", "mainnet", initial)
        txn.put("meta", "initialized", {**initialized, CURSOR_ESTABLISHED: True})
        return initial

    return store.atomic(initialize)
