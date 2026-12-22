"""在扫块事务内登记商城候选收款，保留自动核验任务直到处理完成。"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from django.db import connection
from django.db.models import Q
from django.utils import timezone

from botcore.commerce.recharges import ShopReceivingAddress, ShopRechargeRequest
from botcore.tron.providers import DEFAULT_USDT_CONTRACT
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable
from botcore.tron.transaction_indexes import normalized_tx_id


SHOP_ASSETS = {("TRX", ""), ("USDT", DEFAULT_USDT_CONTRACT)}
SHOP_USDT_CONTRACTS = frozenset(contract for currency, contract in SHOP_ASSETS if currency == "USDT")
_RETRY_SECONDS = (15, 30, 60, 120, 240, 300)
# 未固化只代表暂时不可见，短退避可以更快捕捉固化结果，不能绕过固化校验。
PENDING_RETRY_SECONDS = (3, 5, 10, 20, 30, 60)
_UNCREDITED = Q(
    expected_amount_sun__gt=0,
    status__in=(ShopRechargeRequest.Status.PENDING, ShopRechargeRequest.Status.EXPIRED),
)
_ERROR_INDEX_COLLECTION = "recharge_check_meta"
_ERROR_INDEX_KEY = "unresolved_errors"
_ERROR_MEMBERS_COLLECTION = "recharge_check_errors"
_INFLIGHT_INDEX_KEY = "inflight_checks"
_INFLIGHT_TIMEOUT = timedelta(seconds=30)
_LEGACY_SWEEP_FAILURE_KEY = "sweep_failure"
_SWEEP_FAILURE_COLLECTION = "recharge_sweep_failures"


@dataclass
class ShopReceiptMatches:
    observed: set[tuple[str, int]] = field(default_factory=set)
    automatic: set[tuple[str, int]] = field(default_factory=set)


def is_shop_receipt(currency: str, contract_address: str, amount_sun: int, sender: str, recipient: str) -> bool:
    """商城仅接收正额主网 TRX 或标准 TRC20 USDT 的非自转账。"""
    return (currency, contract_address) in SHOP_ASSETS and amount_sun > 0 and sender != recipient


def earliest_recharge_start(*, after: datetime | None = None) -> datetime | None:
    """根据尚未扫描的区块时间排除已经完整扫过的付款窗口。"""
    orders = ShopRechargeRequest.objects.filter(_UNCREDITED)
    if after is not None:
        orders = orders.filter(expires_at__gt=after)
    return orders.order_by("created_at").values_list("created_at", flat=True).first()


def match_shop_receipts(
    events: Iterable[dict[str, Any]], *, automatic_only: bool = False,
) -> ShopReceiptMatches:
    """按同一区块的时间筛选。已开订单沿用发单时的地址，兼容原有人工申请。"""
    matches = ShopReceiptMatches()
    candidates = [
        (tx_id, event) for event in events
        if (tx_id := normalized_tx_id(event["tx_id"])) and is_shop_receipt(
            event["currency"], event["contract_address"], event["amount_sun"], event["from_address"], event["to_address"],
        )
    ]
    if not candidates:
        return matches

    enabled = {}
    if not automatic_only:
        recipients = sorted({event["to_address"] for _, event in candidates})
        enabled = ShopReceivingAddress.objects.filter(enabled=True).order_by("pk").in_bulk(
            recipients, field_name="address",
        )
    observed_at = candidates[0][1]["block_timestamp"]
    window = _UNCREDITED
    if observed_at is not None:
        window &= Q(created_at__lte=observed_at, expires_at__gt=observed_at)

    # 每个候选最多占用一个地址和一个交易哈希参数，另给状态与时间范围预留参数。
    batch_size = ((connection.features.max_query_params or 1000) - 8) // 2
    for offset in range(0, len(candidates), batch_size):
        batch = candidates[offset:offset + batch_size]
        addresses = {event["to_address"] for _, event in batch}
        condition = window & Q(receiving_address__in=addresses)
        if not automatic_only:
            hashes = {tx_id for tx_id, event in batch if event["to_address"] not in enabled}
            condition |= Q(status=ShopRechargeRequest.Status.PENDING, tx_id__in=hashes)
        orders = ShopRechargeRequest.objects.filter(condition).order_by().values_list(
            "tx_id", "receiving_address", "currency", "expected_amount_sun",
        )
        legacy = set()
        automatic = set()
        for tx_id, address, currency, amount in orders:
            if amount is None:
                legacy.add((tx_id, address))
            else:
                automatic.add((address, currency, amount))
        for tx_id, event in batch:
            key = (event["tx_id"], event["event_index"])
            address = event["to_address"]
            # 固化核验仅接受直接转账的第一个合约，其他索引仍按原规则保留观察记录。
            if event["event_index"] == 0 and (address, event["currency"], event["amount_sun"]) in automatic:
                if observed_at is None:
                    raise ValueError("自动充值候选缺少区块时间，暂时无法核对。")
                matches.automatic.add(key)
                matches.observed.add(key)
            elif address in enabled or (tx_id, address) in legacy:
                matches.observed.add(key)
    return matches


def queue_recharge_check(txn: TronRedisTransaction, event_id: int, created_at: str) -> None:
    """主扫块引用同一事务中新建的事件。"""
    event = txn.get("events", event_id)
    if not event or event.get("id") != event_id:
        raise TronRedisUnavailable("自动充值缺少来源事件。")
    _queue_check(txn, event, created_at, {"event_id": event_id})


def queue_solid_recharge_check(txn: TronRedisTransaction, event: dict[str, Any], created_at: str) -> None:
    """补扫独立保存固化候选，避免提前占用普通订阅的转账索引。"""
    snapshot = {**event, "block_timestamp": event["block_timestamp"].isoformat()}
    _queue_check(txn, event, created_at, {"snapshot": snapshot})


def _queue_check(
    txn: TronRedisTransaction, event: dict[str, Any], created_at: str, source: dict[str, Any],
) -> None:
    tx_id = normalized_tx_id(event["tx_id"])
    if not tx_id:
        raise TronRedisUnavailable("自动充值候选交易编号异常。")
    key = f'{tx_id}:{event["event_index"]}'
    existing = txn.get("recharge_by_transfer", key)
    if existing is not None:
        if type(existing.get("id")) is not int or existing["id"] < 1:
            raise TronRedisUnavailable("充值核对索引无效。")
        return
    check_id = txn.next_id("recharge_checks")
    txn.put("recharge_checks", check_id, {
        "id": check_id, "attempts": 0, "check_path_error": False, "next_attempt_at": created_at, **source,
    })
    txn.put("recharge_by_transfer", key, {"id": check_id})


def due_recharge_checks(store: TronRedisStore, *, now: datetime, limit: int) -> list[dict[str, Any]]:
    """非破坏性读取。进程退出或并发核验时允许重放，由入账事务按事件去重。"""
    events = []
    for check_id in store.due_recharge_checks(now, limit):
        check = store.get("recharge_checks", check_id)
        if check is None:
            # 另一进程在读取到期索引后已提交入账并完成出队。
            continue
        event_id = check.get("event_id")
        event = store.get("events", event_id) if event_id is not None else check.get("snapshot")
        if check.get("id") != check_id or not isinstance(event, dict) or not event or event.get("id") != event_id:
            retry_recharge_check(store, check_id, now=now, check_path_error=True)
            raise TronRedisUnavailable("充值核对任务引用的扫块记录异常。")
        # 消费者只按独立任务编号确认。即使普通事件和补扫任务编号相同，也互不覆盖。
        events.append({**event, "id": check_id})
    return events


def _owns_recharge_check(check: dict[str, Any], token: str | None) -> bool:
    """只允许当前核验领取者修改任务，兼容尚未迁移的旧记录。"""
    current = check.get("check_path_token")
    if token is None:
        return current is None
    return isinstance(current, str) and current == token


def _release_recharge_check(check: dict[str, Any]) -> None:
    check.pop("check_path_inflight", None)
    check.pop("check_path_started_at", None)
    check.pop("check_path_token", None)


def _recharge_check_time(check: dict[str, Any], key: str, error: str) -> datetime:
    try:
        value = datetime.fromisoformat(check[key])
        if value.utcoffset() is not None:
            return value
    except (KeyError, TypeError, ValueError):
        pass
    raise TronRedisUnavailable(error)


def _active_inflight(check: dict[str, Any], now: datetime) -> bool:
    if not check.get("check_path_inflight"):
        return False
    started = _recharge_check_time(
        check, "check_path_started_at", "充值核验任务在途时间无效，请核对持久 Redis。",
    )
    return now - started < _INFLIGHT_TIMEOUT


def recharge_check_claim_is_active(store: TronRedisStore, check_id: int, token: str) -> bool:
    """入账前重新读取领取令牌和有效期。"""
    check = store.get("recharge_checks", check_id)
    return (
        check is not None and _owns_recharge_check(check, token)
        and _active_inflight(check, timezone.now())
    )


def recharge_check_claim_has_expired(store: TronRedisStore, check_id: int) -> bool:
    check = store.get("recharge_checks", check_id)
    return bool(
        check and check.get("check_path_inflight") and not _active_inflight(check, timezone.now())
    )


def finish_recharge_check(store: TronRedisStore, check_id: int, token: str | None = None) -> None:
    """仅在确认已提交或已排除该事件时删除核对任务，保留原始事件及其索引。"""
    def finish(txn: TronRedisTransaction) -> None:
        check = txn.get("recharge_checks", check_id)
        if check is None or not _owns_recharge_check(check, token):
            return
        if token is not None and not _active_inflight(check, timezone.now()):
            return
        txn.delete("recharge_checks", check_id)
        # 首次索引迁移扫描读取提交后的任务集合，因此先暂存删除。
        _update_error_index(txn, check_id, False)
        _remove_inflight(txn, check_id)

    store.atomic(finish)


def _error_index(record: dict[str, Any] | None) -> tuple[bool, set[int] | None] | None:
    if record is None or not isinstance(record, dict):
        return None
    if "blocked" not in record:
        return None
    blocked = record["blocked"]
    if type(blocked) is not bool:
        return None
    if "ids" not in record:
        if type(record.get("version")) is not int or record["version"] != 2:
            return None
        return blocked, None
    values = record.get("ids")
    if "version" in record or not isinstance(values, list):
        return None
    if any(type(value) is not int or value < 1 for value in values):
        return None
    # 旧版索引只在迁移时解析，后续写入会规范化为固定大小的 count。
    return blocked, set(values)


def _check_has_unresolved_error(check: dict[str, Any]) -> bool:
    status = check.get("check_path_error")
    if status is True:
        return True
    if status is False:
        return False
    if "check_path_error" in check:
        return True
    attempts = check.get("attempts")
    return type(attempts) is not int or attempts != 0


def _inflight_entries(record: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    if record is None:
        return []
    if not isinstance(record, dict) or not isinstance(record.get("items"), list):
        return None
    entries: list[dict[str, Any]] = []
    for value in record["items"]:
        if not isinstance(value, dict) or type(value.get("id")) is not int or value["id"] < 1:
            return None
        started_at = value.get("started_at")
        if not isinstance(started_at, str):
            return None
        try:
            parsed = datetime.fromisoformat(started_at)
        except ValueError:
            return None
        if parsed.utcoffset() is None:
            return None
        entries.append({"id": value["id"], "started_at": started_at})
    return entries


def _inflight_blocked_record(record: dict[str, Any] | None, *, now: datetime | None = None) -> bool:
    entries = _inflight_entries(record)
    if entries is None:
        return True
    current = now or timezone.now()
    for entry in entries:
        started = datetime.fromisoformat(entry["started_at"])
        if current - started >= _INFLIGHT_TIMEOUT:
            return True
    return False


def _remove_inflight(txn: TronRedisTransaction, check_id: int) -> None:
    entries = _inflight_entries(txn.get(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY))
    if entries is None:
        return
    remaining = [entry for entry in entries if entry["id"] != check_id]
    if remaining:
        txn.put(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY, {"items": remaining})
    else:
        txn.delete(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY)


def begin_recharge_check(
    store: TronRedisStore, check_id: int, *, started_at: datetime | None = None, allow_takeover: bool = True,
) -> str | None:
    """领取核验任务并返回唯一令牌，短暂正常查询不阻断开单，超时后允许接管。"""
    token = uuid4().hex

    def begin(txn: TronRedisTransaction) -> str | None:
        entries = _inflight_entries(txn.get(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY))
        if entries is None:
            raise TronRedisUnavailable("充值核验在途索引损坏，请核对持久 Redis。")
        check = txn.get("recharge_checks", check_id)
        if check is None:
            return None
        now = timezone.now()
        # 到期集合是候选快照，领取事务需复核最新退避时间。
        ready = _recharge_check_time(check, "next_attempt_at", "充值核对任务重试记录无效。")
        if ready > now or _active_inflight(check, now):
            return None
        if check.get("check_path_inflight") and not allow_takeover:
            return None
        started = (started_at or now).isoformat()
        check["check_path_inflight"] = True
        check["check_path_started_at"] = started
        check["check_path_token"] = token
        txn.put("recharge_checks", check_id, check)
        entries = [entry for entry in entries if entry["id"] != check_id]
        entries.append({"id": check_id, "started_at": started})
        txn.put(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY, {"items": entries})
        return token

    return store.atomic(begin)


def _update_error_index(txn: TronRedisTransaction, check_id: int, failed: bool) -> None:
    """在同一 Redis 事务中维护幂等未解决错误成员。"""
    current = txn.get(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY)
    state = _error_index(current)
    if state is None:
        # 首次创建或修复索引时，由于调用方已暂存当前任务的状态，
        # 全量兼容读取可直接构造事务提交后的成员集合。
        ids, blocked = _legacy_error_state(txn.records("recharge_checks"))
        if current is not None:
            # 损坏的持久索引无法恢复可信状态，保持 fail-closed。
            blocked = True
        for identifier in ids:
            txn.put(_ERROR_MEMBERS_COLLECTION, identifier, {"id": identifier})
        txn.put(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY, {"version": 2, "blocked": blocked})
        return

    blocked, legacy_ids = state
    if legacy_ids is not None:
        # 旧列表只在格式迁移时展开一次，之后通过独立成员 hash 判重。
        for identifier in legacy_ids:
            txn.put(_ERROR_MEMBERS_COLLECTION, identifier, {"id": identifier})
        txn.put(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY, {"version": 2, "blocked": blocked})

    member = txn.get(_ERROR_MEMBERS_COLLECTION, check_id)
    present = member == {"id": check_id}
    if member is not None and not present:
        # 损坏的成员状态不能证明计数正确，保留关闭状态。
        txn.put(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY, {"version": 2, "blocked": True})
        return
    if failed and not present:
        txn.put(_ERROR_MEMBERS_COLLECTION, check_id, {"id": check_id})
    elif not failed and present:
        txn.delete(_ERROR_MEMBERS_COLLECTION, check_id)
    txn.put(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY, {"version": 2, "blocked": blocked})


def _legacy_error_state(records: Iterable[dict[str, Any]]) -> tuple[set[int], bool]:
    ids: set[int] = set()
    blocked = False
    for check in records:
        if not _check_has_unresolved_error(check):
            continue
        identifier = check.get("id")
        if type(identifier) is int and identifier > 0:
            ids.add(identifier)
        else:
            # Preserve the historical fail-closed behavior for malformed records.
            blocked = True
    return ids, blocked


def has_unresolved_recharge_check_errors(store: TronRedisStore) -> bool:
    """判断是否有回执查询路径错误尚未被成功的节点查询清除。"""
    def inspect(txn: TronRedisTransaction) -> bool:
        # WATCH 冲突重放可能跨过在途超时边界，每次事务尝试都必须重新取当前时间。
        now = timezone.now()
        record = txn.get(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY)
        indexed = _error_index(record)
        if indexed is not None:
            blocked, legacy_ids = indexed
            if legacy_ids is not None:
                for identifier in legacy_ids:
                    txn.put(_ERROR_MEMBERS_COLLECTION, identifier, {"id": identifier})
                txn.put(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY, {
                    "version": 2, "blocked": blocked,
                })
                has_errors = bool(legacy_ids)
            else:
                has_errors = txn.count(_ERROR_MEMBERS_COLLECTION) > 0
            if has_errors or blocked:
                return True
            # 正常查询的短暂在途状态不阻断开单，进程异常退出后才由超时标记恢复阻断。
            return _inflight_blocked_record(
                txn.get(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY), now=now,
            )

        # 仅旧数据或损坏的索引需要一次全量兼容扫描。扫描、初始化和
        # 在途状态判断必须属于同一个 watched transaction，避免开单线程
        # 在两个索引读取之间观察到一个混合快照。
        ids, blocked = _legacy_error_state(txn.records("recharge_checks"))
        if record is not None:
            # 持久索引损坏本身就说明状态不可确认，重建有效索引时仍保持阻断。
            blocked = True
        for identifier in ids:
            txn.put(_ERROR_MEMBERS_COLLECTION, identifier, {"id": identifier})
        txn.put(_ERROR_INDEX_COLLECTION, _ERROR_INDEX_KEY, {"version": 2, "blocked": blocked})
        return blocked or bool(ids) or _inflight_blocked_record(
            txn.get(_ERROR_INDEX_COLLECTION, _INFLIGHT_INDEX_KEY), now=now,
        )

    return store.atomic(inspect)


def _sweep_failure(record: dict[str, Any] | None) -> tuple[str, str | None] | None:
    if not isinstance(record, dict):
        return None
    revision = record.get("revision")
    reason = record.get("reason")
    token = record.get("token")
    if (
        not isinstance(revision, str) or not revision
        or not isinstance(reason, str) or not reason
        or (token is not None and (not isinstance(token, str) or not token))
    ):
        return None
    return revision, token


def mark_recharge_sweep_failure(store: TronRedisStore, revision: str, reason: str) -> str:
    """持久记录同一网络配置下的固化补扫故障，避免心跳写入失败时放行开单。"""
    if not revision or not reason:
        raise ValueError("充值固化补扫故障标记缺少配置版本或原因。")
    token = uuid4().hex

    def mark(txn: TronRedisTransaction) -> None:
        # 以配置版本作为记录键，避免旧版本的在途补扫覆盖新版本故障。
        txn.put(_SWEEP_FAILURE_COLLECTION, revision, {
            "revision": revision, "reason": reason, "token": token,
        })
        # 首次升级时把同版本的旧单键记录迁移掉，其他版本的旧记录继续保留。
        legacy = txn.get(_ERROR_INDEX_COLLECTION, _LEGACY_SWEEP_FAILURE_KEY)
        legacy_state = _sweep_failure(legacy)
        if legacy_state is not None and legacy_state[0] == revision:
            txn.delete(_ERROR_INDEX_COLLECTION, _LEGACY_SWEEP_FAILURE_KEY)

    store.atomic(mark)
    return token


def recharge_sweep_failure_state(store: TronRedisStore, revision: str) -> tuple[bool, str | None]:
    """读取当前配置的故障及其版本令牌，供恢复探测后条件清除。"""
    def read(txn: TronRedisTransaction) -> tuple[dict[str, Any] | None, bool]:
        record = txn.get(_SWEEP_FAILURE_COLLECTION, revision)
        if record is not None:
            # 新集合按 key 隔离版本。即使 payload 的 revision 被破坏，也
            # 不能退回旧单键并把持久状态误判为无故障。
            return record, False
        # 兼容迁移前的单键标记。新写入始终使用按版本隔离的集合。
        return txn.get(_ERROR_INDEX_COLLECTION, _LEGACY_SWEEP_FAILURE_KEY), True

    record, legacy = store.atomic(read)
    if record is None:
        return False, None
    state = _sweep_failure(record)
    if state is None:
        return True, None
    marker_revision, token = state
    if marker_revision != revision:
        # 旧单键可能属于已经切换掉的网络配置，兼容时可忽略。新集合
        # 出现版本错配则说明持久状态损坏，必须保持 fail-closed。
        return (False, None) if legacy else (True, None)
    # 迁移前的单键记录没有 token。空字符串只作为旧格式的兼容令牌，
    # 新集合的损坏记录必须保持 None，防止成功探测误删故障标记。
    return True, token if token is not None or not legacy else ""


def has_recharge_sweep_failure(store: TronRedisStore, revision: str) -> bool:
    """只阻断当前配置版本的补扫故障，损坏标记保持关闭以便 fail-closed。"""
    failed, _ = recharge_sweep_failure_state(store, revision)
    return failed


def clear_recharge_sweep_failure(store: TronRedisStore, revision: str, token: str) -> None:
    """仅清除观察到的同一条补扫故障，保留之后写入的新故障。"""
    def clear(txn: TronRedisTransaction) -> None:
        collection = _SWEEP_FAILURE_COLLECTION
        key = revision
        record = txn.get(collection, key)
        if record is None:
            collection = _ERROR_INDEX_COLLECTION
            key = _LEGACY_SWEEP_FAILURE_KEY
            record = txn.get(collection, key)
        state = _sweep_failure(record)
        matches = state is not None and state[0] == revision and state[1] is not None and state[1] == token
        legacy_compat = (
            collection == _ERROR_INDEX_COLLECTION and token == "" and state is not None
            and state[0] == revision and state[1] is None
        )
        if matches or legacy_compat:
            txn.delete(collection, key)

    store.atomic(clear)


def set_recharge_check_error(store: TronRedisStore, check_id: int, failed: bool, token: str | None = None) -> None:
    """持久记录回执查询路径状态，避免 worker 重启丢失最近一次核验结果。"""
    def update(txn: TronRedisTransaction) -> None:
        check = txn.get("recharge_checks", check_id)
        if check is None or not _owns_recharge_check(check, token):
            return
        check["check_path_error"] = failed
        if failed:
            _release_recharge_check(check)
            _remove_inflight(txn, check_id)
        txn.put("recharge_checks", check_id, check)
        _update_error_index(txn, check_id, failed)

    store.atomic(update)


def clear_recharge_check_error(
    store: TronRedisStore, check_id: int, token: str | None = None, *, release: bool = False,
) -> None:
    """记录查询已正常返回，即使链上回执尚未固化也可恢复查询路径就绪。"""
    def clear(txn: TronRedisTransaction) -> None:
        check = txn.get("recharge_checks", check_id)
        if check is None or not _owns_recharge_check(check, token):
            return
        if release:
            # 查询已因配置切换而失效，只放弃本轮领取。旧故障状态仍须等
            # 当前配置下的有效查询成功后才能清除。
            _release_recharge_check(check)
            _remove_inflight(txn, check_id)
            txn.put("recharge_checks", check_id, check)
            return
        check["check_path_error"] = False
        txn.put("recharge_checks", check_id, check)
        _update_error_index(txn, check_id, False)

    store.atomic(clear)


def retry_recharge_check(
    store: TronRedisStore, check_id: int, *, now: datetime, pending: bool = False,
    check_path_error: bool | None = None, token: str | None = None,
) -> None:
    """无法核验时无限重试，未固化和异常路径保留各自的退避计数。

    计数器按路径独立且只增不减，旧记录缺少新字段时从零开始。store.atomic
    负责在并发修改时重放整个读取和写入事务，保证计数单调递增。check_path_error
    只在调用方已确认查询路径失败或成功时更新。
    """
    def defer(txn: TronRedisTransaction) -> None:
        check = txn.get("recharge_checks", check_id)
        if check is None or not _owns_recharge_check(check, token):
            return
        if token is not None and check_path_error is False and not _active_inflight(check, timezone.now()):
            return
        ready = _recharge_check_time(check, "next_attempt_at", "充值核对任务重试记录无效。")
        try:
            for key in ("attempts", "pending_attempts"):
                check.setdefault(key, 0)
                value = check[key]
                if type(value) is not int or value < 0:
                    raise ValueError
        except (TypeError, ValueError, KeyError):
            raise TronRedisUnavailable("充值核对任务重试记录无效。") from None
        _release_recharge_check(check)
        _remove_inflight(txn, check_id)
        if check_path_error is not None:
            check["check_path_error"] = check_path_error
        txn.put("recharge_checks", check_id, check)
        if check_path_error is not None:
            _update_error_index(txn, check_id, check_path_error)
        if ready > now:
            return
        counter_key = "pending_attempts" if pending else "attempts"
        attempts = check[counter_key]
        delays = PENDING_RETRY_SECONDS if pending else _RETRY_SECONDS
        delay = delays[min(attempts, len(delays) - 1)]
        check[counter_key] = attempts + 1
        check["next_attempt_at"] = (now + timedelta(seconds=delay)).isoformat()
        txn.put("recharge_checks", check_id, check)

    store.atomic(defer)
