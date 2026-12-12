"""Normalize account resources and permissions returned by TRON."""

from typing import Any

from botcore.tron.addresses import hex_to_address


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def snapshot_integer(value: Any) -> int:
    """节点可以省略零值，已提供的余额或资源数必须是有效的非负整数。"""
    if isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value < 1 << 63:
        raise ValueError("无效的 TRON 快照数值。")
    return value


def normalize_tron_resource_state(payload: dict[str, Any], *, strict: bool = False) -> dict[str, Any]:
    """快照写入前严格检查资源数值，实时查询保持原有展示规则。"""
    number = snapshot_integer if strict else _safe_int
    energy_limit = number(payload.get("EnergyLimit", 0))
    energy_used = number(payload.get("EnergyUsed", 0))
    net_limit = number(payload.get("NetLimit", 0))
    net_used = number(payload.get("NetUsed", 0))
    free_net_limit = number(payload.get("freeNetLimit", 0))
    free_net_used = number(payload.get("freeNetUsed", 0))
    tron_power_limit = number(payload.get("tronPowerLimit", 0))
    tron_power_used = number(payload.get("tronPowerUsed", 0))

    def normalize_asset_map(value: Any) -> dict[str, int]:
        # java-tron 的 HTTP 接口将资产映射序列化为键值对数组，部分节点直接返回对象。
        if isinstance(value, list):
            entries = {}
            for row in value:
                key = row.get("key") if isinstance(row, dict) else None
                if not isinstance(key, str) or not key.strip() or "value" not in row or key in entries:
                    if strict:
                        raise ValueError("无效的 TRON 资产资源条目。")
                    continue
                entries[key] = row["value"]
            value = entries
        if not isinstance(value, dict):
            if strict:
                raise ValueError("无效的 TRON 资产资源数据。")
            return {}
        return {str(key): number(item) for key, item in sorted(value.items(), key=lambda row: str(row[0]))}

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
        "asset_net_limit": normalize_asset_map(payload.get("assetNetLimit", {})),
        "asset_net_used": normalize_asset_map(payload.get("assetNetUsed", {})),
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
                "address": hex_to_address(raw_address) or raw_address,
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
    """Normalize permissions from an account permission update contract."""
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
    """Normalize permissions in a TRONGrid account response when present."""
    if not any(key in value for key in ("owner_permission", "witness_permission", "active_permission")):
        return {}
    return normalize_permission_state(
        {
            "owner": value.get("owner_permission"),
            "witness": value.get("witness_permission"),
            "actives": value.get("active_permission"),
        }
    )
