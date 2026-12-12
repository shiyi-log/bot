"""为商城收款分支从区块中筛选可人工复核的转账。"""

from collections.abc import Iterable
from typing import Any

from django.db import connection

from botcore.commerce.recharges import ShopReceivingAddress, ShopRechargeRequest, TX_ID_PATTERN
from botcore.tron.providers import DEFAULT_USDT_CONTRACT


SHOP_ASSETS = {("TRX", ""), ("USDT", DEFAULT_USDT_CONTRACT)}
SHOP_USDT_CONTRACTS = frozenset(contract for currency, contract in SHOP_ASSETS if currency == "USDT")


def is_shop_receipt(currency: str, contract_address: str, amount_sun: int, sender: str, recipient: str) -> bool:
    """商城只接受正额主网 TRX 或标准 TRC20 USDT 入账作为复核候选。"""
    return (currency, contract_address) in SHOP_ASSETS and amount_sun > 0 and sender != recipient


def match_shop_receipts(events: Iterable[dict[str, Any]]) -> set[tuple[str, int]]:
    """读取收款配置与待审核地址，并筛选即将提交的区块事件。"""
    candidates = [event for event in events if TX_ID_PATTERN.fullmatch(event["tx_id"]) and is_shop_receipt(
        event["currency"], event["contract_address"], event["amount_sun"], event["from_address"], event["to_address"],
    )]
    if not candidates:
        return set()

    recipients = sorted({event["to_address"] for event in candidates})
    enabled = ShopReceivingAddress.objects.filter(enabled=True).order_by("pk").in_bulk(
        recipients, field_name="address",
    )
    hashes = sorted({event["tx_id"].lower() for event in candidates if event["to_address"] not in enabled})
    pending = set()
    # 给待审核状态预留一个参数，避免大区块超过 SQLite 的绑定上限。
    batch_size = (connection.features.max_query_params or 1000) - 1
    for offset in range(0, len(hashes), batch_size):
        pending.update(ShopRechargeRequest.objects.filter(
            status=ShopRechargeRequest.Status.PENDING, tx_id__in=hashes[offset:offset + batch_size],
        ).values_list("tx_id", "receiving_address").order_by())

    return {
        (event["tx_id"], event["event_index"])
        for event in candidates
        if event["to_address"] in enabled or (event["tx_id"].lower(), event["to_address"]) in pending
    }
