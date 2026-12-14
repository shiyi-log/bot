"""按独立固化游标检查未入账订单的付款窗口，不改动普通扫块与订阅历史。"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from django.utils import timezone

from botcore.commerce.chain_receipts import earliest_recharge_start, match_shop_receipts, queue_solid_recharge_check
from botcore.tron.providers import TronSolidBlockProvider, solid_block_number
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable
from botcore.tron.scan_cursor import RECHARGE_CURSOR as _CURSOR
from botcore.tron.scanner import MAX_SCAN_BACKLOG, parse_block_transfers


logger = logging.getLogger(__name__)
_MAX_READS = 8
_MAX_SECONDS = 8
_Row = dict[str, Any]


def _block_time(block: _Row) -> datetime:
    return datetime.fromtimestamp(block["block_header"]["raw_data"]["timestamp"] / 1000, tz=UTC)


def _position(cursor: _Row | None) -> tuple[int, datetime | None]:
    if cursor is None:
        return 1, None
    try:
        height = cursor["next_block"]
        stamp = cursor["block_timestamp"]
        if type(height) is not int or height < 1:
            raise ValueError
        # 主扫跳过的目标可能尚未固化，不能用未固化时间冒充已处理时间。
        if "skipped_to" in cursor:
            if type(cursor["skipped_to"]) is not int or cursor["skipped_to"] != height or stamp is not None:
                raise ValueError
            return height, None
        previous = datetime.fromisoformat(stamp) if stamp is not None else None
        if (
            (height == 1) != (previous is None)
            or (previous is not None and previous.utcoffset() is None)
        ):
            raise ValueError
        return height, previous
    except (ValueError, TypeError, KeyError):
        raise TronRedisUnavailable("充值固化区块游标无效。") from None


def _commit(store: TronRedisStore, expected: _Row | None, updated: _Row, candidates: list[_Row]) -> bool:
    """网络和订单查询均已完成。游标被其他进程推进时放弃本轮旧结果。"""
    def write(txn: TronRedisTransaction) -> bool:
        if txn.get("cursor", _CURSOR) != expected:
            return False
        now = timezone.now().isoformat()
        for event in candidates:
            queue_solid_recharge_check(txn, event, now)
        txn.put("cursor", _CURSOR, updated)
        return True

    return store.atomic(write)


def sweep_recharge_blocks(
    provider: TronSolidBlockProvider, store: TronRedisStore, *, should_stop: Callable[[], bool] | None = None,
) -> int:
    """仅在未覆盖的付款窗口内补扫，返回本轮已提交的固化区块数。"""
    deadline = monotonic() + _MAX_SECONDS
    reads = 0

    def stopped() -> bool:
        return monotonic() >= deadline or (should_stop is not None and should_stop())

    def fetch(height: int | None) -> _Row | None:
        nonlocal reads
        if reads >= _MAX_READS or stopped():
            return None
        reads += 1
        block = provider.get_solid_block(height, deadline=deadline)
        if height is not None and solid_block_number(block) != height:
            raise ValueError("固化区块高度与请求不一致。")
        return block

    cursor = store.get("cursor", _CURSOR)
    first, previous = _position(cursor)
    opening = earliest_recharge_start(after=previous)
    if opening is None:
        return 0
    head = fetch(None)
    if head is None:
        return 0
    tip = solid_block_number(head)
    head_time = _block_time(head)
    if tip < first or head_time < opening:
        return 0

    gap = previous is None or opening > previous
    boundary = tip - MAX_SCAN_BACKLOG
    jump = first <= boundary
    if jump and gap:
        # 首单或空档后的新单仅从开窗算积压。边界块只读时间，不解析交易。
        edge = fetch(boundary)
        if edge is None:
            return 0
        edge_time = _block_time(edge)
        if edge_time >= head_time or (previous is not None and edge_time <= previous):
            raise ValueError("充值固化区块时间顺序异常。")
        jump = edge_time >= opening

    start = first
    if jump:
        start = tip
    elif gap:
        # 仅在最近的可扫范围定位，旧版跨轮保存的定位点不得让补扫退回历史。
        seek = (cursor or {}).get("seek", {})
        low, high = max(first, boundary + 1), tip
        probe = max(low, tip - int((head_time - opening).total_seconds() // 3) - 1)
        if not isinstance(seek, dict):
            raise TronRedisUnavailable("充值固化定位记录无效。")
        if seek.get("opening") == opening.isoformat():
            saved_low, saved_high = seek.get("low"), seek.get("high")
            if (
                type(saved_low) is not int or type(saved_high) is not int
                or not first <= saved_low <= saved_high <= tip
            ):
                raise TronRedisUnavailable("充值固化定位范围与当前链头不符。")
            if saved_high >= low:
                low, high = max(low, saved_low), saved_high
                probe = (low + high) // 2
        while low < high:
            block = fetch(probe)
            if block is None:
                return 0
            if _block_time(block) < opening:
                low = probe + 1
            else:
                high = probe
            # 跨轮保留二分范围。节点超时或预算耗尽不会把定位中间点当作已扫高度。
            updated = {
                "next_block": first, "block_timestamp": previous.isoformat() if previous else None,
                "seek": {"opening": opening.isoformat(), "low": low, "high": high},
            }
            if cursor and "skipped_to" in cursor:
                updated["skipped_to"] = first
            if not _commit(store, cursor, updated, []):
                return 0
            cursor = updated
            probe = (low + high) // 2
        start = low

    count = 0
    for height in range(start, tip + 1):
        if stopped():
            break
        block = head if height == tip else fetch(height)
        if block is None:
            break
        stamp = _block_time(block)
        if stamp < opening or (previous is not None and stamp <= previous):
            raise ValueError("充值固化区块时间顺序异常。")
        events = parse_block_transfers(block, height)
        matches = match_shop_receipts(events, automatic_only=True)
        candidates = [event for event in events if (event["tx_id"], event["event_index"]) in matches.automatic]
        updated = {"next_block": height + 1, "block_timestamp": stamp.isoformat()}
        if not _commit(store, cursor, updated, candidates):
            break
        if jump:
            logger.warning(
                "tron.recharge_backlog_skipped first_skipped_block=%d last_skipped_block=%d latest=%d "
                "固化充值积压超过 %d 块，已跳至最新固化块。仅需人工核对跳过区间内的订单付款窗口。",
                first, tip - 1, tip, MAX_SCAN_BACKLOG,
            )
        count += 1
        cursor, previous = updated, stamp
        if height == tip:
            break
        opening = earliest_recharge_start(after=stamp)
        if opening is None or opening > stamp:
            break
    return count
