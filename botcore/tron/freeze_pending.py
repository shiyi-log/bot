"""只读检查固定 TRON FullNode 的待打包池。仅产生未确认线索，不推进扫块游标。"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPException
from time import monotonic
from typing import Any

from django.utils import timezone

from botcore.tron.addresses import hex_to_address
from botcore.tron.providers import _MAINNET_GENESIS, TronGridProvider, TronRateLimited, _address_lookup_object
from botcore.tron.transaction_indexes import normalized_tx_id
from botcore.tron.usdt_freeze import MULTISIG_ADDRESS, pending_freeze_target, validate_multisig_input


_BUDGET_SECONDS = 2
_BATCH_LIMIT = 12
_CACHE_LIMIT = 4096
_HEX = re.compile(r"[0-9a-fA-F]+")
_OWNER = re.compile(r"41[0-9a-fA-F]{40}")


class PendingProvider(TronGridProvider):
    """单独使用固定节点和限流状态。每个轮询线程复用自己的客户端。"""

    def __init__(self, api_url: str, api_key: str = "") -> None:
        super().__init__(api_url, api_key)
        self._checked_url = ""
        self._irrelevant: set[str] = set()
        self._position = 0

    def pending_ids(self, deadline: float) -> list[str]:
        if self._checked_url != self.api_url:
            genesis = _address_lookup_object(self._post("/wallet/getblockbynum", {"num": 0}, deadline=deadline))
            if str(genesis.get("blockID", "")).lower() != _MAINNET_GENESIS:
                raise ValueError("待打包交易节点不属于 TRON 主网。")
            self._checked_url = self.api_url
            self._irrelevant.clear()
            self._position = 0
        result = _address_lookup_object(self._get("/wallet/gettransactionlistfrompending", deadline=deadline))
        ids = result.get("txId") if result else []
        if not isinstance(ids, list):
            raise ValueError("待打包交易列表无效。")
        unique = dict.fromkeys(tx_id for item in ids if (tx_id := normalized_tx_id(item)))
        if ids and not unique:
            raise ValueError("待打包交易列表缺少有效交易编号。")
        self._irrelevant.intersection_update(unique)
        return list(unique)

    def next_batch(self, deadline: float) -> Iterator[str]:
        """请求之前移动起点，即使某个请求超时也给之后的交易留出下轮机会。"""
        ids = self.pending_ids(deadline)
        requests = 0
        for _ in range(len(ids)):
            if requests >= _BATCH_LIMIT or monotonic() >= deadline:
                break
            position = self._position % len(ids)
            self._position = position + 1
            tx_id = ids[position]
            if tx_id not in self._irrelevant:
                requests += 1
                yield tx_id

    def inspect_pending(self, tx_id: str, deadline: float, now: datetime) -> dict[str, Any] | None:
        tx = _address_lookup_object(self._post("/wallet/gettransactionfrompending", {"value": tx_id}, deadline=deadline))
        # 读取列表后交易可能已经入块或被丢弃。空结果、缺失字段及异常响应都允许下轮重查。
        if not tx or normalized_tx_id(tx.get("txID")) != tx_id or tx.get("ret") or "blockNumber" in tx:
            return None
        raw = tx.get("raw_data")
        contracts = raw.get("contract") if isinstance(raw, dict) else None
        if not isinstance(contracts, list) or len(contracts) != 1 or not isinstance(contracts[0], dict):
            return None
        contract = contracts[0]
        parameter = contract.get("parameter")
        value = parameter.get("value") if isinstance(parameter, dict) else None
        if not isinstance(value, dict) or not isinstance(contract.get("type"), str):
            return None
        target = None
        if contract["type"] == "TriggerSmartContract":
            wallet = value.get("contract_address")
            data = value.get("data")
            if not isinstance(wallet, str) or not isinstance(data, str) or len(data) < 8:
                return None
            # 把已知多签调用的截断回包留给下一轮，避免将其误记为普通交易。
            validate_multisig_input(wallet if wallet == MULTISIG_ADDRESS else hex_to_address(wallet), data)
            target = pending_freeze_target(value)
        if target is None:
            if len(self._irrelevant) < _CACHE_LIMIT:
                self._irrelevant.add(tx_id)
            return None
        if not _valid_envelope(tx, tx_id, now):
            return None
        owner = value.get("owner_address")
        if not isinstance(owner, str) or not _OWNER.fullmatch(owner):
            return None
        amounts = (value.get("call_value", 0), value.get("call_token_value", 0))
        if any(type(amount) is not int or amount != 0 for amount in amounts):
            return None
        if monotonic() >= deadline or not self._is_wallet_owner(owner, deadline):
            return None
        return {
            "alert_type": "usdt_freeze_pending", "address_value": target, "tx_id": tx_id, "event_index": 0,
            "observed_at": now, "expires_at": min(
                datetime.fromtimestamp(raw["expiration"] / 1000, UTC), now + timedelta(seconds=60),
            ),
        }

    def _is_wallet_owner(self, owner: str, deadline: float) -> bool:
        # 任意地址都能构造相同的调用参数，额外检查多签成员资格。仍须等上链回执确认执行结果。
        data = _address_lookup_object(self._post("/wallet/triggerconstantcontract", {
            "visible": True, "contract_address": MULTISIG_ADDRESS, "owner_address": hex_to_address(owner),
            "function_selector": "isOwner(address)", "parameter": owner[2:].zfill(64),
        }, deadline=deadline))
        status = data.get("result")
        answer = data.get("constant_result")
        if not isinstance(status, dict) or status.get("result") is not True or answer not in (
            ["0" * 64], ["1".zfill(64)],
        ):
            raise ValueError("无法确认待打包交易发起人的多签成员资格。")
        return answer == ["1".zfill(64)]


def _valid_envelope(tx: dict[str, Any], tx_id: str, now: datetime) -> bool:
    """只检查节点提供的交易原文摘要、签名格式与有效期。签名和账户权限由节点校验。"""
    expires = tx["raw_data"].get("expiration")
    latest_expiry = (now + timedelta(days=1)).timestamp() * 1000
    if type(expires) is not int or not now.timestamp() * 1000 < expires <= latest_expiry:
        return False
    encoded = tx.get("raw_data_hex")
    if not isinstance(encoded, str) or len(encoded) % 2 or not _HEX.fullmatch(encoded):
        return False
    if sha256(bytes.fromhex(encoded)).hexdigest() != tx_id:
        return False
    signatures = tx.get("signature")
    return isinstance(signatures, list) and bool(signatures) and all(
        isinstance(signature, str) and len(signature) == 130 and _HEX.fullmatch(signature)
        and int(signature[:64], 16) and int(signature[64:128], 16)
        and int(signature[128:], 16) in (0, 1, 27, 28)
        for signature in signatures
    )


def poll_pending(provider: PendingProvider, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """单轮限量抽查，命中项始终允许重读，去重与通知由调用方在同一 Redis 事务处理。"""
    deadline = monotonic() + _BUDGET_SECONDS
    alerts = []
    failure = None
    inspected = False
    for tx_id in provider.next_batch(deadline):
        try:
            alert = provider.inspect_pending(tx_id, deadline, now or timezone.now())
            inspected = True
        except TronRateLimited:
            if not alerts:
                raise
            break
        except (HTTPException, OSError, ValueError) as error:
            failure = error
            continue
        if alert:
            alerts.append(alert)
    # 部分交易读取失败不能让其他交易错过下一次轮询。
    if failure and not inspected:
        raise failure
    return [alert for alert in alerts if alert["expires_at"] > (now or timezone.now())]
