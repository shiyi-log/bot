"""独立采集交易池及公开群线索，不修改链上提案状态、扫块游标或商城凭证。"""

import os
from datetime import datetime

from django.utils import timezone

from botcore.models import TronAlert, TronFreezeSettings
from botcore.modules import module_enabled
from botcore.tron.contracts import DEFAULT_USDT_CONTRACT
from botcore.tron.freeze_config import PENDING, SENTINEL_WARNING, availability, pending_url, source_since
from botcore.tron.freeze_events import prepare_freeze_delivery, queue_freeze_delivery, track_evidence
from botcore.tron.freeze_pending import PendingProvider, poll_pending
from botcore.tron.freeze_sentinel import poll_sentinel
from botcore.tron.providers import TronConfigurationError, configure_tron_provider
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


class FreezeSource:
    """单个来源持有独立的客户端、限流和轮询周期，每次读取前复核配置。"""

    def __init__(self, kind: str):
        if kind not in (PENDING, SENTINEL_WARNING):
            raise ValueError("不支持的冻结预警来源。")
        self.kind = kind
        self.pending = None
        self.balances = None

    def _balance_provider(self):
        # 余额始终从项目原有的账户接口查询，专用交易池节点无需支持 v1。
        try:
            self.balances, _ = configure_tron_provider(previous=self.balances)
        except TronConfigurationError:
            self.balances = None
        return self.balances

    def poll(self) -> tuple[int, int]:
        pending = self.kind == PENDING
        available = availability()
        if not available["pending_available" if pending else "sentinel_available"]:
            return 0, 0
        modules = ("tron",) if pending else ("tron", "accounts")
        if not module_enabled(*modules):
            return 0, 0
        config = _config()
        since = source_since(config, self.kind)
        if not since:
            return 0, 0
        store = get_tron_store()
        previous = cursor = None
        if pending:
            if self.pending is None or self.pending.api_url != pending_url():
                self.pending = PendingProvider(pending_url(), os.getenv("TRON_PENDING_API_KEY", "").strip())
            signals = poll_pending(self.pending)
        else:
            previous = store.get("freeze_source_cursor", "sentinel")
            after = None
            if previous is not None and previous.get("since") == since.isoformat():
                after = previous.get("message_id")
                if type(after) is not int or not 0 <= after < 2**31:
                    raise TronRedisUnavailable("群消息游标无效。")
            last_id, signals = poll_sentinel(config.sentinel_account, after, since)
            cursor = {"message_id": last_id, "since": since.isoformat()}

        now = timezone.now()
        candidates = {
            _source_key(row): _record(row) for row in signals
            if since < row["observed_at"] and now < row["expires_at"]
            and not store.get("freeze_signal_index", _source_key(row))
        }
        if (not candidates and cursor == previous) or not module_enabled(*modules):
            return 0, 0
        monitored, subscriptions, groups = prepare_freeze_delivery(
            list(candidates.values()), self._balance_provider() if candidates else None,
        )
        # 慢请求期间可能停用来源或更换账号。旧轮次不得覆盖新基线。
        if not module_enabled(*modules) or source_since(_config(), self.kind) != since:
            return 0, 0

        def commit(txn: TronRedisTransaction) -> tuple[int, int]:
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
            return len(identifiers), queue_freeze_delivery(txn, identifiers, subscriptions, groups)

        return store.atomic(commit)
