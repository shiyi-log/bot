from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from django.db import connection, transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from botcore.models import BotSettings, TronAddress, TronAlert, TronBlockCursor, TronTransferEvent

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
DEFAULT_USDT_CONTRACT = "TXLAQ63Xg1NAzckPwKHvzw7CSEmLMEqcdj"

try:
    import fcntl
except ImportError:  # pragma: no cover - SQLite production is supported on Unix hosts.
    fcntl = None


def _base58_decode(value: str) -> bytes:
    number = 0
    for char in value:
        number = number * 58 + BASE58_ALPHABET.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\x00" * (len(value) - len(value.lstrip("1"))) + raw


def is_valid_tron_address(address: str) -> bool:
    if len(address) != 34 or not address.startswith("T"):
        return False
    try:
        decoded = _base58_decode(address)
    except ValueError:
        return False
    if len(decoded) != 25 or decoded[0] != 0x41:
        return False
    payload, checksum = decoded[:-4], decoded[-4:]
    expected = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return checksum == expected


@dataclass(frozen=True)
class TronSnapshot:
    balance_sun: int
    usdt_balance_sun: int = 0
    latest_transaction_id: str = ""
    resource_state: dict[str, Any] = field(default_factory=dict)
    permission_state: dict[str, Any] = field(default_factory=dict)


class TronProvider(Protocol):
    def get_snapshot(self, address: str) -> TronSnapshot: ...


class TronBlockProvider(Protocol):
    def get_latest_block_number(self) -> int: ...

    def get_block(self, number: int) -> dict[str, Any]: ...


class TronConfigurationError(Exception):
    """The runtime settings prevent this TRON operation."""


class TronAddressChanged(Exception):
    """The address selected for a snapshot changed before it could be saved."""


class TronSnapshotFetchError(Exception):
    """The provider failed to return a snapshot."""


def parse_tron_api_keys(raw: str) -> list[str]:
    parts = re.split(r"[\s,;，；]+", str(raw or "").strip())
    return list(dict.fromkeys(part for part in (item.strip() for item in parts) if part))


def resolve_tron_api_key(settings: BotSettings) -> str:
    return settings.tron_api_key.strip() or os.getenv(settings.tron_api_key_env_var, "").strip()


def configure_tron_provider(*, require_monitoring: bool = False) -> tuple[TronGridProvider, BotSettings]:
    """Enforce the network gate and build a provider for the requested operation."""
    if os.getenv("ENABLE_TRON_NETWORK", "0") != "1":
        raise TronConfigurationError("TRON network is disabled; set ENABLE_TRON_NETWORK=1 explicitly.")
    settings = BotSettings.load()
    api_key = resolve_tron_api_key(settings)
    if not parse_tron_api_keys(api_key):
        raise TronConfigurationError(f"{settings.tron_api_key_env_var} is required.")
    if require_monitoring and not settings.tron_monitor_enabled:
        raise TronConfigurationError("TRON monitoring is disabled in settings.")
    return TronGridProvider(settings.tron_api_url, api_key, os.getenv("TRON_USDT_CONTRACT", "")), settings


class TronGridProvider:
    """Read-only provider for public TRON account and transaction endpoints."""

    def __init__(self, api_url: str, api_key: str, usdt_contract: str = DEFAULT_USDT_CONTRACT):
        self.api_url = api_url.rstrip("/")
        self.api_keys = parse_tron_api_keys(api_key)
        self.usdt_contract = usdt_contract.strip() or DEFAULT_USDT_CONTRACT
        self._key_index = 0

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        url = f"{self.api_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return self._request_json(url)

    def _request_json(self, url: str, *, data: bytes | None = None) -> dict[str, Any]:
        keys = self.api_keys or [""]
        start = self._key_index % len(keys)
        self._key_index += 1
        for offset in range(len(keys)):
            key = keys[(start + offset) % len(keys)]
            headers = {"TRON-PRO-API-KEY": key} if key else {}
            if data is not None:
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(url, data=data, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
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

    def get_latest_block_number(self) -> int:
        payload = self._post("/wallet/getnowblock", {})
        return int(((payload.get("block_header") or {}).get("raw_data") or {}).get("number", 0))

    def get_block(self, number: int) -> dict[str, Any]:
        return self._post("/wallet/getblockbynum", {"num": number})

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request_json(f"{self.api_url}{path}", data=json.dumps(payload).encode())


def _hex_to_address(value: str) -> str:
    try:
        raw = bytes.fromhex(value.removeprefix("0x"))
    except ValueError:
        return ""
    if len(raw) == 20:
        raw = b"\x41" + raw
    if len(raw) != 21 or raw[0] != 0x41:
        return ""
    payload = raw
    checksum = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    number = int.from_bytes(payload + checksum, "big")
    output = ""
    while number:
        number, remainder = divmod(number, 58)
        output = BASE58_ALPHABET[remainder] + output
    return "1" * (len(payload + checksum) - len((payload + checksum).lstrip(b"\0"))) + output


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def normalize_tron_resource_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Return stable account-only Energy/Bandwidth values for change detection."""

    energy_limit = _safe_int(payload.get("EnergyLimit"))
    energy_used = _safe_int(payload.get("EnergyUsed"))
    net_limit = _safe_int(payload.get("NetLimit"))
    net_used = _safe_int(payload.get("NetUsed"))
    free_net_limit = _safe_int(payload.get("freeNetLimit"))
    free_net_used = _safe_int(payload.get("freeNetUsed"))
    tron_power_limit = _safe_int(payload.get("tronPowerLimit"))
    tron_power_used = _safe_int(payload.get("tronPowerUsed"))

    def normalize_asset_map(value: Any) -> dict[str, int]:
        if not isinstance(value, dict):
            return {}
        return {str(key): _safe_int(item) for key, item in sorted(value.items(), key=lambda row: str(row[0]))}

    return {
        "energy_limit": energy_limit,
        "energy_used": energy_used,
        "energy_available": max(energy_limit - energy_used, 0),
        "net_limit": net_limit,
        "net_used": net_used,
        "free_net_limit": free_net_limit,
        "free_net_used": free_net_used,
        "bandwidth_available": max(net_limit + free_net_limit - net_used - free_net_used, 0),
        "tron_power_limit": tron_power_limit,
        "tron_power_used": tron_power_used,
        "asset_net_limit": normalize_asset_map(payload.get("assetNetLimit")),
        "asset_net_used": normalize_asset_map(payload.get("assetNetUsed")),
    }


def _normalize_permission(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    normalized = {
        "type": _normalize_permission_type(value.get("type")),
        "id": _safe_int(value.get("id")),
        "permission_name": str(value.get("permission_name", "")),
        "threshold": _safe_int(value.get("threshold")),
        "parent_id": _safe_int(value.get("parent_id")),
        "operations": str(value.get("operations", "")),
        "keys": [],
    }
    for key in value.get("keys") or []:
        if not isinstance(key, dict):
            continue
        raw_address = str(key.get("address", ""))
        normalized["keys"].append(
            {
                "address": _hex_to_address(raw_address) or raw_address,
                "weight": _safe_int(key.get("weight")),
            }
        )
    return normalized


def _normalize_permission_type(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    aliases = {
        "0": "Owner",
        "1": "Witness",
        "2": "Active",
        "owner": "Owner",
        "witness": "Witness",
        "active": "Active",
    }
    return aliases.get(text.lower(), text)


def normalize_permission_state(value: dict[str, Any]) -> dict[str, Any]:
    return {
        "owner_permission": _normalize_permission(value.get("owner")),
        "witness_permission": _normalize_permission(value.get("witness")),
        "active_permissions": [
            _normalize_permission(permission)
            for permission in (value.get("actives") or [])
            if isinstance(permission, dict)
        ],
    }


def normalize_account_permission_state(value: dict[str, Any]) -> dict[str, Any]:
    if not any(key in value for key in ("owner_permission", "witness_permission", "active_permission")):
        return {}
    return normalize_permission_state(
        {
            "owner": value.get("owner_permission"),
            "witness": value.get("witness_permission"),
            "actives": value.get("active_permission"),
        }
    )


def _transaction_succeeded(tx: dict[str, Any]) -> bool:
    results = tx.get("ret") or []
    return bool(results) and all(str(item.get("contractRet", "")).upper() == "SUCCESS" for item in results)


@contextmanager
def _scanner_process_lock():
    """Serialize SQLite scanner processes; row locks cover other databases."""

    if connection.vendor != "sqlite":
        yield
        return
    if fcntl is None:
        raise RuntimeError("SQLite block scanning requires Unix file locking support.")
    database_name = str(connection.settings_dict.get("NAME", "default"))
    identity = hashlib.sha256(database_name.encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"telegram-tron-bot-scanner-{identity}.lock"
    with lock_path.open("a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def parse_block_transfers(block: dict[str, Any], block_number: int, usdt_contract: str = DEFAULT_USDT_CONTRACT) -> list[dict[str, Any]]:
    timestamp = ((block.get("block_header") or {}).get("raw_data") or {}).get("timestamp")
    block_time = datetime.fromtimestamp(int(timestamp) / 1000, tz=timezone.get_current_timezone()) if timestamp else None
    events = []
    for tx in block.get("transactions") or []:
        if not _transaction_succeeded(tx):
            continue
        tx_id = str(tx.get("txID", ""))
        for index, contract in enumerate(((tx.get("raw_data") or {}).get("contract") or [])):
            value = contract.get("parameter", {}).get("value", {})
            if contract.get("type") == "TransferContract":
                from_address = _hex_to_address(str(value.get("owner_address", "")))
                to_address = _hex_to_address(str(value.get("to_address", "")))
                if from_address and to_address:
                    events.append({"block_number": block_number, "block_timestamp": block_time, "tx_id": tx_id, "event_index": index, "currency": "TRX", "contract_address": "", "from_address": from_address, "to_address": to_address, "amount_sun": int(value.get("amount", 0) or 0)})
            elif contract.get("type") == "TriggerSmartContract":
                data = str(value.get("data", ""))
                contract_address = _hex_to_address(str(value.get("contract_address", "")))
                if data.lower().startswith("a9059cbb") and len(data) >= 136 and contract_address.lower() == usdt_contract.lower():
                    to_address = _hex_to_address(data[32:72])
                    amount = int(data[72:136], 16)
                    from_address = _hex_to_address(str(value.get("owner_address", "")))
                    if from_address and to_address:
                        events.append({"block_number": block_number, "block_timestamp": block_time, "tx_id": tx_id, "event_index": index, "currency": "USDT", "contract_address": contract_address, "from_address": from_address, "to_address": to_address, "amount_sun": amount})
    return events


def parse_block_alerts(block: dict[str, Any], block_number: int) -> list[dict[str, Any]]:
    timestamp = ((block.get("block_header") or {}).get("raw_data") or {}).get("timestamp")
    block_time = datetime.fromtimestamp(int(timestamp) / 1000, tz=timezone.get_current_timezone()) if timestamp else None
    alerts: list[dict[str, Any]] = []
    for tx in block.get("transactions") or []:
        if not _transaction_succeeded(tx):
            continue
        tx_id = str(tx.get("txID", ""))
        for index, contract in enumerate(((tx.get("raw_data") or {}).get("contract") or [])):
            value = contract.get("parameter", {}).get("value", {})
            contract_type = contract.get("type")
            if contract_type == "TriggerSmartContract":
                data = str(value.get("data", ""))
                if not data.lower().startswith("095ea7b3") or len(data) < 136:
                    continue
                owner_address = _hex_to_address(str(value.get("owner_address", "")))
                spender_address = _hex_to_address(data[32:72])
                contract_address = _hex_to_address(str(value.get("contract_address", "")))
                if not owner_address or not spender_address or not contract_address:
                    continue
                alerts.append(
                    {
                        "alert_type": TronAlert.Type.AUTHORIZATION_CHANGED,
                        "address_value": owner_address,
                        "block_number": block_number,
                        "block_timestamp": block_time,
                        "tx_id": tx_id,
                        "event_index": index,
                        "current_value": {
                            "contract_address": contract_address,
                            "owner_address": owner_address,
                            "spender_address": spender_address,
                            "amount_raw": str(int(data[72:136], 16)),
                        },
                    }
                )
            elif contract_type == "AccountPermissionUpdateContract":
                owner_address = _hex_to_address(str(value.get("owner_address", "")))
                if not owner_address:
                    continue
                alerts.append(
                    {
                        "alert_type": TronAlert.Type.PERMISSION_CHANGED,
                        "address_value": owner_address,
                        "block_number": block_number,
                        "block_timestamp": block_time,
                        "tx_id": tx_id,
                        "event_index": index,
                        "current_value": normalize_permission_state(value),
                    }
                )
    return alerts


def scan_blocks(provider: TronBlockProvider, *, confirmations: int = 20, batch_size: int = 20) -> dict[str, int]:
    """Fetch without a write lock and commit only the block still due at the cursor."""
    latest = provider.get_latest_block_number()
    target = latest - max(confirmations, 0)
    cursor, _ = TronBlockCursor.objects.get_or_create(network="mainnet")
    result = {"latest": latest, "scanned": 0, "events": 0, "matched": 0, "alerts": 0}
    while result["scanned"] < max(batch_size, 1):
        number = _next_scan_block(cursor, target)
        if number > target:
            break
        block = provider.get_block(number)
        events = parse_block_transfers(block, number, getattr(provider, "usdt_contract", DEFAULT_USDT_CONTRACT))
        alerts = parse_block_alerts(block, number)

        with _scanner_process_lock(), transaction.atomic():
            _reserve_sqlite_write(TronBlockCursor.objects.filter(pk=cursor.pk), "next_block")
            cursor = TronBlockCursor.objects.select_for_update().get(pk=cursor.pk)
            if number != _next_scan_block(cursor, target):
                continue
            matched, created_alerts = _write_scanned_block(events, alerts)
            cursor.last_scanned_block = number
            cursor.next_block = number + 1
            cursor.save(update_fields=["last_scanned_block", "next_block", "updated_at"])
        result["scanned"] += 1
        result["events"] += len(events)
        result["matched"] += matched
        result["alerts"] += created_alerts
    return result


def _next_scan_block(cursor: TronBlockCursor, target: int) -> int:
    return cursor.next_block if cursor.next_block > 0 else max(0, target)


def _reserve_sqlite_write(queryset: QuerySet, field: str) -> None:
    # SQLite ignores select_for_update. Make a write before the first in-transaction read,
    # so a competing writer can finish without forcing a stale read-to-write lock upgrade.
    if connection.vendor == "sqlite":
        queryset.update(**{field: F(field)})


def _write_scanned_block(events: list[dict[str, Any]], alerts: list[dict[str, Any]]) -> tuple[int, int]:
    relevant_addresses = {alert["address_value"] for alert in alerts}
    for event in events:
        relevant_addresses.update((event["from_address"], event["to_address"]))
    monitored = (
        TronAddress.objects.select_for_update()
        .filter(enabled=True)
        .order_by("pk")
        .in_bulk(sorted(relevant_addresses), field_name="address")
    )
    matched = 0
    for event in events:
        if event["from_address"] not in monitored and event["to_address"] not in monitored:
            continue
        TronTransferEvent.objects.get_or_create(
            tx_id=event["tx_id"],
            event_index=event["event_index"],
            defaults=event,
        )
        matched += 1

    created_alerts = 0
    for parsed_alert in alerts:
        alert = dict(parsed_alert)
        address = monitored.get(alert.pop("address_value"))
        if address is None:
            continue
        permission_changed = alert["alert_type"] == TronAlert.Type.PERMISSION_CHANGED
        _, created = TronAlert.objects.get_or_create(
            address=address,
            alert_type=alert["alert_type"],
            tx_id=alert["tx_id"],
            event_index=alert["event_index"],
            defaults={**alert, "previous_value": address.permission_snapshot if permission_changed else {}},
        )
        if created:
            created_alerts += 1
            if permission_changed and address.permission_snapshot != alert["current_value"]:
                address.permission_snapshot = alert["current_value"]
                address.save(update_fields=["permission_snapshot", "updated_at"])
    return matched, created_alerts


def _current_address(monitored: TronAddress, *, require_enabled: bool) -> TronAddress:
    selected = TronAddress.objects.filter(pk=monitored.pk, address=monitored.address)
    if require_enabled:
        selected = selected.filter(enabled=True)
    _reserve_sqlite_write(selected, "last_checked_at")
    try:
        return selected.select_for_update().get()
    except TronAddress.DoesNotExist:
        raise TronAddressChanged("TRON address changed during the check.") from None


def _record_snapshot_error(
    monitored: TronAddress, checked_at: datetime, exc: Exception, *, require_enabled: bool
) -> None:
    with transaction.atomic():
        current = _current_address(monitored, require_enabled=require_enabled)
        if current.last_checked_at and current.last_checked_at > checked_at:
            return
        current.status = TronAddress.Status.ERROR
        reason = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
        current.last_error = f"TRON provider error ({reason})."
        current.last_checked_at = checked_at
        current.save(update_fields=["status", "last_error", "last_checked_at", "updated_at"])


def check_address(
    monitored: TronAddress, provider: TronProvider, *, require_enabled: bool = False
) -> TronAddress:
    """Fetch an address once and record its result using the shared snapshot writer."""
    checked_at = timezone.now()
    try:
        snapshot = provider.get_snapshot(monitored.address)
    except Exception as exc:  # provider failures are isolated per address
        _record_snapshot_error(monitored, checked_at, exc, require_enabled=require_enabled)
        raise TronSnapshotFetchError("TRON address check failed.") from None
    return apply_snapshot(monitored, snapshot, checked_at=checked_at, require_enabled=require_enabled)


def poll_enabled_addresses(provider: TronProvider) -> dict[str, int]:
    result = {"checked": 0, "updated": 0, "errors": 0}
    # Finish the database read before calling the provider or acquiring write locks.
    for monitored in TronAddress.objects.filter(enabled=True).only("address"):
        result["checked"] += 1
        try:
            check_address(monitored, provider, require_enabled=True)
        except TronAddressChanged:
            continue
        except TronSnapshotFetchError:
            result["errors"] += 1
        else:
            result["updated"] += 1
    return result


def apply_snapshot(
    monitored: TronAddress,
    snapshot: TronSnapshot,
    *,
    checked_at: datetime | None = None,
    require_enabled: bool = False,
) -> TronAddress:
    """Persist a snapshot and its resource transition against the current address row."""
    checked_at = checked_at or timezone.now()
    with transaction.atomic():
        current = _current_address(monitored, require_enabled=require_enabled)
        if current.last_checked_at and current.last_checked_at > checked_at:
            return current
        fields = [
            "balance_sun", "usdt_balance_sun", "last_transaction_id", "status",
            "last_error", "last_checked_at", "updated_at",
        ]
        if snapshot.resource_state:
            previous_resources = current.resource_snapshot
            if previous_resources and previous_resources != snapshot.resource_state:
                TronAlert.objects.create(
                    address=current,
                    alert_type=TronAlert.Type.RESOURCE_CHANGED,
                    previous_value=previous_resources,
                    current_value=snapshot.resource_state,
                )
            current.resource_snapshot = snapshot.resource_state
            fields.append("resource_snapshot")
        if not current.permission_snapshot and snapshot.permission_state:
            current.permission_snapshot = snapshot.permission_state
            fields.append("permission_snapshot")
        current.balance_sun = snapshot.balance_sun
        current.usdt_balance_sun = snapshot.usdt_balance_sun
        current.last_transaction_id = snapshot.latest_transaction_id
        current.status = TronAddress.Status.OK
        current.last_error = ""
        current.last_checked_at = checked_at
        current.save(update_fields=fields)
    return current
