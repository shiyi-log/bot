"""按独立固化游标检查未入账订单的付款窗口，不改动普通扫块与订阅历史。"""

from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from django.utils import timezone

from botcore.commerce.chain_receipts import earliest_recharge_start, match_shop_receipts, queue_solid_recharge_check
from botcore.tron.providers import TronSolidBlockProvider, solid_block_number
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable
from botcore.tron.scanner import parse_block_transfers


_CURSOR = "shop_solid"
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
        previous = datetime.fromisoformat(stamp) if stamp is not None else None
        if (
            type(height) is not int or height < 1 or (height == 1) != (previous is None)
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

    if previous is None or opening > previous:
        # 只在窗口间存在空档时定位。三秒仅用于首次估算探测点，跳过的范围必须由固化时间证明。
        seek = (cursor or {}).get("seek", {})
        low, high = first, tip
        probe = max(low, tip - int((head_time - opening).total_seconds() // 3) - 1)
        if not isinstance(seek, dict):
            raise TronRedisUnavailable("充值固化定位记录无效。")
        if seek.get("opening") == opening.isoformat():
            low, high = seek.get("low"), seek.get("high")
            if type(low) is not int or type(high) is not int or not first <= low <= high <= tip:
                raise TronRedisUnavailable("充值固化定位范围与当前链头不符。")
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
            if not _commit(store, cursor, updated, []):
                return 0
            cursor = updated
            probe = (low + high) // 2
        first = low

    count = 0
    for height in range(first, tip + 1):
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
        count += 1
        cursor, previous = updated, stamp
        if height == tip:
            break
        opening = earliest_recharge_start(after=stamp)
        if opening is None or opening > stamp:
            break
    return count
