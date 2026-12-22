"""独立采集交易池及公开群线索，不修改链上提案状态、扫块游标或商城凭证。"""

from datetime import datetime, timedelta

from django.utils import timezone

from botcore.models import TronAlert, TronFreezeSettings
from botcore.modules import module_enabled
from botcore.network import network_enabled
from botcore.network_health import generation
from botcore.network_options import pending_connection
from botcore.tron.contracts import DEFAULT_USDT_CONTRACT
from botcore.tron.freeze_config import PENDING, SENTINEL_WARNING, source_since
from botcore.tron.freeze_events import prepare_freeze_delivery, queue_freeze_delivery, track_evidence
from botcore.tron.freeze_pending import PendingProvider, poll_pending
from botcore.tron.freeze_sentinel import SentinelUnavailable, poll_sentinel
from botcore.tron.providers import TronConfigurationError, configure_tron_provider, parse_tron_api_keys
from botcore.tron.redis_store import TronRedisTransaction, TronRedisUnavailable, get_tron_store
from botcore.tron.transaction_indexes import alert_index_keys
from botcore.tron.usdt_freeze import MULTISIG_ADDRESS


def _source_key(signal: dict) -> str:
    if signal["alert_type"] == PENDING:
        return f"pending:{signal['tx_id'].lower()}:{signal['event_index']}"
    return f"sentinel:{signal['message_id']}"


def _record(signal: dict) -> dict:
    current = {
        "target_address": signal["address_value"],
        "observed_at": signal["observed_at"].isoformat(),
        "expires_at": signal["expires_at"].isoformat(),
    }
    if signal["alert_type"] == PENDING:
        current.update(contract_address=DEFAULT_USDT_CONTRACT, multisig_address=MULTISIG_ADDRESS)
    else:
        current["message_id"] = signal["message_id"]
    return {
        "alert_type": signal["alert_type"], "address_value": signal["address_value"],
        "block_number": None, "block_timestamp": None, "tx_id": signal.get("tx_id", ""),
        "event_index": signal.get("event_index", 0), "previous_value": {}, "current_value": current,
    }


def _already_mined(txn: TronRedisTransaction, record: dict) -> bool:
    if record["alert_type"] != PENDING:
        return False
    for kind in (TronAlert.Type.USDT_FREEZE_PROPOSED, TronAlert.Type.USDT_FROZEN):
        key = alert_index_keys(record["address"], {**record, "alert_type": kind})[0]
        if txn.get("alert_index", key):
            return True
    return False


def _config():
    return TronFreezeSettings.objects.select_related("sentinel_account").filter(pk=1).first()


def _sentinel_retry_key(config: TronFreezeSettings) -> str:
    return f"sentinel_retry:{config.sentinel_telegram_id}"


def _retry_deadline(record: dict | None) -> datetime | None:
    if record is None:
        return None
    if not isinstance(record, dict):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。")
    value = record.get("retry_at")
    if not isinstance(value, str):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。")
    try:
        deadline = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。") from None
    if timezone.is_naive(deadline):
        raise TronRedisUnavailable("TRONSentinel 限流记录无效。")
    return deadline


def _sentinel_retry_active(store, key: str, now: datetime) -> bool:
    """读取限流期限，并在过期时原子清理，避免新进程在期限内访问 Telegram。"""

    record = store.get("freeze_source_cursor", key)
    deadline = _retry_deadline(record)
    if deadline is None:
        return False
    if deadline > now:
        return True

    def check(txn: TronRedisTransaction) -> bool:
        record = txn.get("freeze_source_cursor", key)
        deadline = _retry_deadline(record)
        if deadline is None:
            return False
        if deadline > now:
            return True
        txn.delete("freeze_source_cursor", key)
        return False

    return store.atomic(check)


def _remember_sentinel_retry(store, key: str, now: datetime, retry_after: int) -> None:
    deadline = now + timedelta(seconds=max(1, retry_after))

    def save(txn: TronRedisTransaction) -> None:
        previous = _retry_deadline(txn.get("freeze_source_cursor", key))
        if previous and previous > deadline:
            deadline_to_save = previous
        else:
            deadline_to_save = deadline
        txn.put("freeze_source_cursor", key, {"retry_at": deadline_to_save.isoformat()})

    store.atomic(save)


class _StaleSource(RuntimeError):
    """在 Redis 事务真正执行前中止已失效的采集轮次。"""


class FreezeSource:
    """单个来源持有独立的客户端、限流和轮询周期，每次读取前复核配置。"""

    def __init__(self, kind: str):
        if kind not in (PENDING, SENTINEL_WARNING):
            raise ValueError("不支持的冻结预警来源。")
        self.kind = kind
        self.pending = None
        self.balances = None
        self.waiting_reason = ""
        self.identity = None

    def _balance_provider(self):
        # 余额始终从项目原有的账户接口查询，专用交易池节点无需支持 v1。
        try:
            self.balances, _ = configure_tron_provider(previous=self.balances)
        except TronConfigurationError:
            self.balances = None
        return self.balances

    def _can_read(self) -> bool:
        pending = self.kind == PENDING
        modules = ("tron",) if pending else ("tron", "accounts")
        if not network_enabled("tron" if pending else "telegram_account"):
            self.waiting_reason = "network_disabled"
        elif not module_enabled(*modules):
            self.waiting_reason = "module_disabled"
        else:
            self.waiting_reason = ""
        return not self.waiting_reason

    def poll(self) -> tuple[int, int]:
        if not self._can_read():
            return 0, 0
        pending = self.kind == PENDING
        worker_name = "freeze_pending" if pending else "freeze_sentinel"
        # 读取配置前记录来源版本，识别一次采集期间关闭又重新开启的开关。
        revision = generation(worker_name)
        config = _config()
        if not pending:
            account = config.sentinel_account if config else None
            self.identity = (
                config.sentinel_account_id if config else None,
                config.sentinel_telegram_id if config else None,
                account.telegram_id if account else None,
                account.status if account else None,
            )
        since = source_since(config, self.kind)
        if not since:
            self.waiting_reason = "no_sources"
            return 0, 0
        connection = pending_connection() if pending else None
        if connection is not None:
            # 地址和密钥来自同一份配置。只换密钥也要换客户端，原样保存则保留限流。
            url, key = connection
            if not url:
                self.pending = None
                self.waiting_reason = "configuration"
                return 0, 0
            if not self.pending or self.pending.api_url != url or self.pending.api_keys != parse_tron_api_keys(key):
                self.pending = PendingProvider(url, key)

        def still_current() -> bool:
            if not self._can_read():
                return False
            if pending and pending_connection() != connection:
                self.waiting_reason = "configuration"
                return False
            if source_since(_config(), self.kind) != since:
                self.waiting_reason = "no_sources"
                return False
            return generation(worker_name) == revision

        store = get_tron_store()
        previous = cursor = None
        if pending:
            signals = poll_pending(self.pending)
        else:
            retry_key = _sentinel_retry_key(config)
            if _sentinel_retry_active(store, retry_key, timezone.now()):
                self.waiting_reason = "rate_limited"
                return 0, 0
            previous = store.get("freeze_source_cursor", "sentinel")
            after = None
            if previous is not None and previous.get("since") == since.isoformat():
                after = previous.get("message_id")
                if type(after) is not int or not 0 <= after < 2**31:
                    raise TronRedisUnavailable("群消息游标无效。")
            try:
                last_id, signals = poll_sentinel(config.sentinel_account, after, since)
            except SentinelUnavailable as error:
                if error.rate_limited:
                    try:
                        _remember_sentinel_retry(store, retry_key, timezone.now(), error.retry_after)
                    except TronRedisUnavailable:
                        # 保留当前轮次从 Telegram 得到的退避期限，避免存储故障把它缩短为普通重试。
                        pass
                raise
            cursor = {"message_id": last_id, "since": since.isoformat()}

        now = timezone.now()
        candidates = {
            _source_key(row): _record(row) for row in signals
            if since < row["observed_at"] and now < row["expires_at"]
            and not store.get("freeze_signal_index", _source_key(row))
        }
        if (not candidates and cursor == previous) or not still_current():
            return 0, 0
        monitored, subscriptions, groups = prepare_freeze_delivery(
            list(candidates.values()), self._balance_provider() if candidates else None,
        )

        def commit(txn: TronRedisTransaction) -> tuple[int, int]:
            # 余额查询或 Redis 事务冲突重试期间可能切换来源，每次提交前都重新核对。
            if not still_current():
                return 0, 0
            if cursor is not None:
                if txn.get("freeze_source_cursor", "sentinel") != previous:
                    return 0, 0
                # 首轮、无关消息和未匹配的地址同样推进消息游标。
                txn.put("freeze_source_cursor", "sentinel", cursor)
            identifiers = []
            created = timezone.now()
            for key, candidate in candidates.items():
                address = monitored.get(candidate["address_value"])
                if not address or txn.get("freeze_signal_index", key):
                    continue
                if datetime.fromisoformat(candidate["current_value"]["expires_at"]) <= created:
                    continue
                record = {
                    **candidate, "address": address.pk, "address_label": address.label,
                    "created_at": created.isoformat(),
                }
                if _already_mined(txn, record):
                    continue
                pk = txn.next_id("alerts")
                record["id"] = pk
                track_evidence(txn, record)
                txn.put("alerts", pk, record)
                txn.put("freeze_signal_index", key, {"id": pk})
                if record["tx_id"]:
                    txn.put("alert_index", alert_index_keys(address.pk, record)[0], {"id": pk})
                identifiers.append(pk)
            queued = queue_freeze_delivery(txn, identifiers, subscriptions, groups)
            # queue_freeze_delivery 会继续修改同一事务。若期间切换了网络或来源，
            # 直接抛出让 Redis 事务放弃执行，避免旧轮次的告警、通知和游标落盘。
            if not still_current():
                raise _StaleSource()
            return len(identifiers), queued

        try:
            return store.atomic(commit)
        except _StaleSource:
            return 0, 0
