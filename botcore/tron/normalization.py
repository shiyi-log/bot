"""Normalize account resources and permissions returned by TRON."""

from typing import Any

from botcore.tron.addresses import hex_to_address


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
