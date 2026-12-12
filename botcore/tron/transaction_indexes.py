"""统一扫块、旧库导入和商城查证使用的交易索引。"""

from botcore.tron.block_transfers import TRON_TX_ID_PATTERN


def normalized_tx_id(value: object) -> str | None:
    """只折叠合法交易哈希的大小写，其他历史标识保留原样精确匹配。"""
    return value.lower() if isinstance(value, str) and TRON_TX_ID_PATTERN.fullmatch(value) else None


def event_index_keys(tx_id: str, event_index: int) -> tuple[str, ...]:
    """首项用于写入，读取时同时兼容原样和全大写旧键。"""
    normalized = normalized_tx_id(tx_id)
    variants = (normalized, tx_id, normalized.upper()) if normalized else (tx_id,)
    return tuple(f"{value}:{event_index}" for value in dict.fromkeys(variants))


def alert_index_keys(address_id: int, alert: dict) -> tuple[str, ...]:
    return tuple(
        f"{address_id}:{alert['alert_type']}:{suffix}"
        for suffix in event_index_keys(alert["tx_id"], alert["event_index"])
    )
