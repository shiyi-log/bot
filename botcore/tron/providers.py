"""Read-only TRON provider interfaces, credential resolution, and TRONGrid transport."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Protocol

from botcore.models import BotSettings
from botcore.tron.normalization import normalize_account_permission_state, normalize_tron_resource_state

DEFAULT_USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
ADDRESS_LOOKUP_TIMEOUT = 30
ADDRESS_HISTORY_LIMIT = 20
_BLOCK_ID = re.compile(r"[0-9a-fA-F]{64}")
# 扫描后还要把 number + 1 保存到有符号 64 位的游标字段。
_MAX_SCANNABLE_BLOCK = (1 << 63) - 2


@dataclass(frozen=True)
class TronSnapshot:
    """Point-in-time balances, transaction, resource, and permission data."""

    balance_sun: int
    usdt_balance_sun: int = 0
    latest_transaction_id: str = ""
    resource_state: dict[str, Any] = field(default_factory=dict)
    permission_state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TronAddressDetails:
    """用于实时地址查询的独立读取结果。"""

    account: dict[str, Any]
    resources: dict[str, Any]
    balances: dict[str, Any]
    token_transfers: list[dict[str, Any]]
    native_transactions: list[dict[str, Any]]


class TronProvider(Protocol):
    """Read account snapshots for address monitoring."""

    def get_snapshot(self, address: str) -> TronSnapshot: ...


class TronBlockProvider(Protocol):
    """Read block height and transactions for confirmed block scanning."""

    def get_latest_block_number(self) -> int: ...

    def get_block(self, number: int) -> dict[str, Any]: ...


class TronConfigurationError(Exception):
    """The runtime settings prevent this TRON operation."""


def parse_tron_api_keys(raw: str) -> list[str]:
    """Split and deduplicate configured keys while preserving order."""
    parts = re.split(r"[\s,;，；]+", str(raw or "").strip())
    return list(dict.fromkeys(part for part in (item.strip() for item in parts) if part))


def resolve_tron_api_key(settings: BotSettings) -> str:
    """Read stored configuration with an environment fallback."""
    return settings.tron_api_key.strip() or os.getenv(settings.tron_api_key_env_var, "").strip()


def configure_tron_provider(*, require_monitoring: bool = False) -> tuple[TronGridProvider, BotSettings]:
    """Enforce the network gate and build a provider for the requested operation."""
    if os.getenv("ENABLE_TRON_NETWORK", "0") != "1":
        raise TronConfigurationError("TRON network is disabled; set ENABLE_TRON_NETWORK=1 explicitly.")
    settings = BotSettings.objects.filter(singleton_key=1).first() or BotSettings()
    api_key = resolve_tron_api_key(settings)
    if not parse_tron_api_keys(api_key):
        raise TronConfigurationError(f"{settings.tron_api_key_env_var} is required.")
    if require_monitoring and not settings.tron_monitor_enabled:
        raise TronConfigurationError("TRON monitoring is disabled in settings.")
    return TronGridProvider(settings.tron_api_url, api_key, os.getenv("TRON_USDT_CONTRACT", "")), settings


def _address_lookup_object(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("success") is False or "Error" in payload or "error" in payload:
        raise ValueError("Invalid TRON address lookup response")
    return payload


def _validate_address_lookup_permissions(account: dict[str, Any]) -> None:
    active_permissions = account.get("active_permission")
    if active_permissions is None:
        active_permissions = []
    if not isinstance(active_permissions, list):
        raise ValueError("Invalid TRON address lookup active permissions")

    permissions = [
        permission for name in ("owner_permission", "witness_permission")
        if (permission := account.get(name)) is not None
    ]
    for permission in [*permissions, *active_permissions]:
        if not isinstance(permission, dict):
            raise ValueError("Invalid TRON address lookup permission")
        keys = permission.get("keys")
        if keys is not None and (not isinstance(keys, list) or any(not isinstance(key, dict) for key in keys)):
            raise ValueError("Invalid TRON address lookup permission keys")


def _address_lookup_rows(payload: Any, limit: int) -> list[dict[str, Any]]:
    rows = _address_lookup_object(payload).get("data")
    if not isinstance(rows, list):
        raise ValueError("Invalid TRON address lookup records")
    rows = rows[:limit]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("Invalid TRON address lookup record")
    return rows


def _block_number(payload: Any) -> int:
    if not isinstance(payload, dict) or payload.get("success") is False or "Error" in payload or "error" in payload:
        raise ValueError("无效的 TRON 区块响应。")
    header = payload.get("block_header")
    raw_data = header.get("raw_data") if isinstance(header, dict) else None
    if not isinstance(raw_data, dict) or not raw_data:
        raise ValueError("无效的 TRON 区块头。")

    id_number = None
    if "blockID" in payload:
        block_id = payload["blockID"]
        if not isinstance(block_id, str) or not _BLOCK_ID.fullmatch(block_id):
            raise ValueError("无效的 TRON 区块 ID。")
        id_number = int(block_id[:16], 16)

    # 创世区块的高度为零，节点可能省略区块头中的默认值。
    number = raw_data.get("number", 0 if id_number == 0 else None)
    if isinstance(number, str) and re.fullmatch(r"[0-9]{1,19}", number):
        number = int(number)
    if type(number) is not int or not 0 <= number <= _MAX_SCANNABLE_BLOCK:
        raise ValueError("无效的 TRON 区块高度。")
    if id_number is not None and number != id_number:
        raise ValueError("TRON 区块头和区块 ID 的高度不一致。")
    return number


class TronGridProvider:
    """Read-only provider for public TRON account and transaction endpoints."""

    def __init__(self, api_url: str, api_key: str, usdt_contract: str = DEFAULT_USDT_CONTRACT):
        self.api_url = api_url.rstrip("/")
        self.api_keys = parse_tron_api_keys(api_key)
        self.usdt_contract = usdt_contract.strip() or DEFAULT_USDT_CONTRACT
        self._key_index = 0

    def _get(
        self, path: str, params: dict[str, str] | None = None, *, deadline: float | None = None,
    ) -> dict[str, Any]:
        url = f"{self.api_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return self._request_json(url, deadline=deadline)

    def _request_json(
        self, url: str, *, data: bytes | None = None, deadline: float | None = None,
    ) -> dict[str, Any]:
        keys = self.api_keys or [""]
        start = self._key_index % len(keys)
        self._key_index += 1
        for offset in range(len(keys)):
            timeout = min(20, deadline - monotonic()) if deadline is not None else 20
            if timeout <= 0:
                raise TimeoutError("TRON address lookup timed out")
            key = keys[(start + offset) % len(keys)]
            headers = {"TRON-PRO-API-KEY": key} if key else {}
            if data is not None:
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(url, data=data, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and offset < len(keys) - 1:
                    continue
                raise
        raise RuntimeError("TRON API request failed")

    def get_snapshot(self, address: str) -> TronSnapshot:
        account = self._get(f"/v1/accounts/{address}")
        account_rows = account.get("data") or []
        account_data = account_rows[0] if account_rows else {}
        balance = int(account_data.get("balance", 0) or 0)
        usdt_balance = 0
        for token in account_data.get("trc20") or []:
            if not isinstance(token, dict):
                continue
            for contract, value in token.items():
                if str(contract).lower() == self.usdt_contract.lower():
                    usdt_balance = int(value or 0)
                    break
        transactions = self._get(
            f"/v1/accounts/{address}/transactions",
            {"limit": "1", "order_by": "block_timestamp,desc", "only_confirmed": "true"},
        )
        rows = transactions.get("data") or []
        transaction_id = str(rows[0].get("txID", "")) if rows else ""
        resources = self._post("/wallet/getaccountresource", {"address": address, "visible": True})
        return TronSnapshot(
            balance_sun=balance,
            usdt_balance_sun=usdt_balance,
            latest_transaction_id=transaction_id,
            resource_state=normalize_tron_resource_state(resources),
            permission_state=normalize_account_permission_state(account_data),
        )

    def get_address_details(self, address: str) -> TronAddressDetails | None:
        """在同一超时窗口内只读查询账户与近期确认交易。"""
        deadline = monotonic() + ADDRESS_LOOKUP_TIMEOUT
        account_request = {"address": address, "visible": True}
        account = _address_lookup_object(self._post("/wallet/getaccount", account_request, deadline=deadline))
        if not account:
            return None
        _validate_address_lookup_permissions(account)

        resources = _address_lookup_object(self._post("/wallet/getaccountresource", account_request, deadline=deadline))
        account_path = f"/v1/accounts/{address}"
        balance_rows = _address_lookup_rows(self._get(account_path, deadline=deadline), 1)
        history_params = {
            "limit": str(ADDRESS_HISTORY_LIMIT), "only_confirmed": "true", "order_by": "block_timestamp,desc",
        }
        token_transfers = _address_lookup_rows(self._get(
            f"{account_path}/transactions/trc20",
            {**history_params, "contract_address": self.usdt_contract},
            deadline=deadline,
        ), ADDRESS_HISTORY_LIMIT)
        native_transactions = _address_lookup_rows(self._get(
            f"{account_path}/transactions", history_params, deadline=deadline,
        ), ADDRESS_HISTORY_LIMIT)
        return TronAddressDetails(
            account, resources, balance_rows[0] if balance_rows else {}, token_transfers, native_transactions,
        )

    def get_latest_block_number(self) -> int:
        return _block_number(self._post("/wallet/getnowblock", {}))

    def get_block(self, number: int) -> dict[str, Any]:
        block = self._post("/wallet/getblockbynum", {"num": number})
        if _block_number(block) != number:
            raise ValueError("TRON 节点返回的区块高度与请求不一致。")
        transactions = block.get("transactions", [])
        if not isinstance(transactions, list) or any(not isinstance(row, dict) for row in transactions):
            raise ValueError("无效的 TRON 区块交易列表。")
        return block

    def _post(self, path: str, payload: dict[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._request_json(f"{self.api_url}{path}", data=json.dumps(payload).encode(), deadline=deadline)
