"""维护主网扫块游标及其独立的恢复标记。"""

from typing import Any

from django.utils import timezone

from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable


CURSOR_LOST = "TRON Redis 扫块游标丢失或重置，请先恢复存储。"
CURSOR_ESTABLISHED = "mainnet_cursor_established"
_BEFORE_GENESIS = -1


def is_scan_cursor_established(cursor: dict[str, Any]) -> bool:
    """判断持久游标是否已选定下一待扫高度。

    next_block 大于零，或 last_scanned_block 为创世块前的哨兵 -1 时返回 True。
    旧版的全零默认游标返回 False。调用方提供包含这两个整数字段的记录。
    """
    return cursor["next_block"] > 0 or cursor["last_scanned_block"] == _BEFORE_GENESIS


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
    """先保存起扫高度，确保首次读块失败重试时沿用同一位置。"""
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
        # next_block 为 0 时，区分已选定的创世块与旧版默认游标。
        initial = {
            "next_block": first_block,
            "last_scanned_block": _BEFORE_GENESIS if first_block == 0 else 0,
            "updated_at": timezone.now().isoformat(),
        }
        txn.put("cursor", "mainnet", initial)
        txn.put("meta", "initialized", {**initialized, CURSOR_ESTABLISHED: True})
        return initial

    return store.atomic(initialize)
