"""使用同一套 Telegram 排版发送转账、资源采样和链上告警。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.utils import timezone

from botcore.bot.tron_permission_summary import permission_summary
from botcore.commerce.services import format_sun
from botcore.models import TronAlert, TronNotification, TronSubscription
from botcore.private_notices.switches import allows
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.approval_history import approval_key
from botcore.tron.freeze_config import EXTERNAL_TYPES, PENDING, SENTINEL_RESULT, source_active
from botcore.tron.notification_events import (
    FREEZE_ALERT_TYPES,
    RESOURCE_METRICS,
    authorization_title,
    resource_changes,
    transfer_direction,
    trc10_direction,
    valid_daily_totals,
)
from botcore.tron.providers import DEFAULT_USDT_CONTRACT
from botcore.tron.telegram_message import TELEGRAM_TEXT_LIMIT, TRONSCAN_URL, TronMessage, telegram_text_length
from botcore.tron.transaction_indexes import normalized_tx_id
from botcore.tron.usdt_freeze import MULTISIG_ADDRESS


_Record = dict[str, Any]
_ALERT_LABELS = {
    TronAlert.Type.RESOURCE_CHANGED: "资源变动",
    TronAlert.Type.AUTHORIZATION_CHANGED: "合约授权变动",
    TronAlert.Type.PERMISSION_CHANGED: "账户权限变动",
    TronAlert.Type.TRC10_TRANSFER: "TRC10 转账",
}


@dataclass(frozen=True)
class _Message:
    text: str
    options: dict[str, Any]
    event_label: str
    detail_url: str = ""


def _amount(sun: int, currency: str) -> str:
    # 只补足两位小数，保留最小单位，避免小额转账显示为零。
    units, _, fraction = format_sun(sun).partition(".")
    return f"{units}.{fraction.ljust(2, '0')} {currency}"


class _Notice(TronMessage):
    def __init__(self, title: str) -> None:
        super().__init__()
        self.event_label = title
        self.paragraph(f"🔔账户变化 → [ {title} ]")

    def transfer_addresses(self, sender: str, recipient: str) -> None:
        self.address("转账地址", sender)
        self.address("收款地址", recipient)

    def transaction(self, observed_at: str, tx_id: str, *, label: str = "交易时间") -> _Message:
        local_time = timezone.localtime(datetime.fromisoformat(observed_at))
        self.paragraph(f"⏰{label}：{local_time:%Y-%m-%d %H:%M:%S}")
        if normalized := normalized_tx_id(tx_id):
            return self.with_button("查询交易详情", f"transaction/{normalized}")
        self.paragraph("交易哈希：")
        self.append(tx_id, "code")
        return _Message("".join(self.parts), {"entities": self.entities}, self.event_label)

    def with_button(self, label: str, path: str) -> _Message:
        return self.with_url(label, f"{TRONSCAN_URL}/{path}")

    def with_url(self, label: str, url: str) -> _Message:
        button = {"text": label, "url": url}
        options = {"entities": self.entities, "reply_markup": {"inline_keyboard": [[button]]}}
        return _Message("".join(self.parts), options, self.event_label, detail_url=button["url"])


def notification_message(record: _Record, subscription: TronSubscription, source: _Record | None) -> _Message | None:
    """历史消息可回退至原正文。冻结提醒需要当前告警，无法核实则取消。"""
    if record.get("alert_type") in FREEZE_ALERT_TYPES:
        if (
            record["kind"] != TronNotification.Kind.RESOURCE or record.get("tx_parts")
            or not source or type(source.get("id")) is not int or source["id"] != record["source_id"]
        ):
            return None
        return _alert(record, subscription, source)
    if source and source.get("parts"):
        if tx_id := normalized_tx_id(record.get("group_tx_id")):
            return _grouped_message(tx_id, record["observed_at"], subscription, source["parts"])
        # 分组标识损坏时无法确认各段属于同笔交易，只回退至第一条仍在监听的原文。
        return _one_message(source["parts"][0][0], subscription, None)
    return _one_message(record, subscription, source)


def _one_message(
    record: _Record, subscription: TronSubscription, source: _Record | None, *, standalone: bool = True,
) -> _Message:
    if source is not None and type(source.get("id")) is int and source["id"] == record["source_id"]:
        if record["kind"] == TronNotification.Kind.TRANSFER:
            message = _transfer(record, subscription, source, standalone=standalone)
        else:
            message = _alert(record, subscription, source)
        if message is not None:
            return message
    text = record["text"]
    if subscription.remark:
        text = f"{text}\n地址备注：{subscription.remark}"
    # 旧消息可能包含备注、地址或自定义文字，日志只使用已知事件类型。
    if record["kind"] == TronNotification.Kind.TRANSFER:
        label = "转账提醒"
    else:
        kind = record.get("alert_type")
        label = _ALERT_LABELS.get(kind, "资源提醒") if isinstance(kind, str) else "资源提醒"
    return _Message(text, {}, label)


def _grouped_message(
    tx_id: str, observed_at: str, subscription: TronSubscription, parts: list[tuple[_Record, _Record | None]],
) -> _Message:
    """同一交易的不同去向和合约变动分段显示，只发一个详情按钮。"""
    message = _Notice("交易变动")
    shown: list[str] = []
    remark = subscription.remark
    for part, source in parts:
        if not source or normalized_tx_id(source.get("tx_id")) != tx_id:
            source = None
        # 多个收付款方分段显示时，不把同一份账户余额重复当成各段的交易后余额。
        section_message = _one_message(part, subscription, source, standalone=len(parts) == 1)
        if len(parts) == 1:
            return section_message
        text, options = section_message.text, section_message.options
        # 每段保留自身标题，时间与按钮共用。按完整段落截断，不能切开可复制地址。
        content, separator, _ = text.rpartition("\n\n⏰")
        prefix = "🔔账户变化 → "
        if separator and "reply_markup" in options:
            section = "\n\n" + content.removeprefix(prefix)
            entities = options["entities"]
        else:
            # 仅用仍在监听的当前段落原文回退，避免带回已暂停的主段落或另一笔交易的数据。
            section = "\n\n" + part["text"].partition("\n区块时间：")[0]
            if remark:
                section += f"\n地址备注：{remark}"
                remark = ""
            entities = []
        if message.offset + telegram_text_length(section) > TELEGRAM_TEXT_LIMIT - 100 or len(message.entities) + len(entities) > 100:
            break
        shift = message.offset + 2 - telegram_text_length(prefix)
        message.append(section)
        message.entities.extend({**entity, "offset": entity["offset"] + shift} for entity in entities)
        shown.append(section_message.event_label)
    if shown:
        message.event_label = "、".join(dict.fromkeys(shown))
    if len(shown) < len(parts):
        message.paragraph(f"另有 {len(parts) - len(shown)} 项变动，请查看交易详情。")
    return message.transaction(observed_at, tx_id, label="变化时间")


def _matches_transaction(record: _Record, source: _Record) -> bool:
    tx_id = source.get("tx_id")
    return (
        source.get("block_timestamp") == record["observed_at"]
        and isinstance(tx_id, str) and 1 <= len(tx_id) <= 128 and tx_id.isprintable()
    )


def _transfer(
    record: _Record, subscription: TronSubscription, event: _Record, *, standalone: bool,
) -> _Message | None:
    address = subscription.address.address
    if not (
        _matches_transaction(record, event)
        and event.get("currency") in ("TRX", "USDT")
        and type(event.get("amount_sun")) is int and event["amount_sun"] > 0
        and all(
            isinstance(event.get(key), str) and is_valid_tron_address(event[key])
            for key in ("from_address", "to_address")
        )
        and address in (event["from_address"], event["to_address"])
        and valid_daily_totals(record.get("daily_totals"))
    ):
        return None
    direction = transfer_direction(address, event["from_address"], event["to_address"])
    if "asset_events" in event:
        combined = _asset_message(record, subscription, event, direction, standalone=standalone)
        if combined is not None:
            return combined
    available = record.get("asset_available") if standalone and "asset_event_ids" not in record else None
    return _single_transfer(event, direction, event["amount_sun"], available)


def _single_transfer(event: _Record, direction: str, amount: int, available: object) -> _Message:
    currency = event["currency"]
    message = _Notice(f"{currency} {direction}")
    message.transfer_addresses(event["from_address"], event["to_address"])
    message.paragraph(f"💵交易金额：{_amount(amount, currency)}")
    if isinstance(available, dict):
        has_balance = False
        for symbol in ("TRX", "USDT"):
            balance = available.get(symbol)
            if type(balance) is int and 0 <= balance < 1 << 63:
                message.paragraph(f"💵{symbol}可用余额：{_amount(balance, symbol)}")
                has_balance = True
        if has_balance:
            message.append("\n")
    return message.transaction(event["block_timestamp"], event["tx_id"])


def _asset_message(
    record: _Record, subscription: TronSubscription, event: _Record, direction: str, *, standalone: bool,
) -> _Message | None:
    tx_id = normalized_tx_id(event["tx_id"])
    if not tx_id or direction == "自转账":
        return None
    amounts = {event["currency"]: event["amount_sun"]}
    for pk, other in zip(record["asset_event_ids"][1:], event["asset_events"], strict=True):
        if not (
            isinstance(other, dict) and other.get("id") == pk
            and normalized_tx_id(other.get("tx_id")) == tx_id
            and all(other.get(k) == event.get(k) for k in (
                "block_number", "block_timestamp", "from_address", "to_address",
            ))
            and other.get("currency") in ("TRX", "USDT")
            and type(other.get("amount_sun")) is int and other["amount_sun"] > 0
        ):
            return None
        currency = other["currency"]
        amounts[currency] = amounts.get(currency, 0) + other["amount_sun"]
    available = record.get("asset_available")
    usage = record.get("asset_usage")
    if not isinstance(available, dict) or not isinstance(usage, dict):
        return None
    # 资源消耗合在转账段内，关闭资源通知或重开后不展示旧明细，转账金额照常汇总。
    observed_at = datetime.fromisoformat(record["observed_at"])
    if (
        direction != "支出" or not subscription.resource_started_at
        or subscription.resource_started_at >= observed_at
        or not allows(getattr(subscription, "notice_rules", {}), "resource", observed_at)
    ):
        usage = {}
    resources = {
        k: usage[k] for k in RESOURCE_METRICS if type(usage.get(k)) is int and 0 < usage[k] < 1 << 63
    }
    if len(amounts) + len(resources) < 2:
        return _single_transfer(event, direction, amounts[event["currency"]], available if standalone else None)
    message = _Notice(f"资产{direction}")
    items = [currency for currency in ("TRX", "USDT") if currency in amounts]
    items.extend(RESOURCE_METRICS[field][0] for field in resources)
    message.event_label += f"（{'、'.join(items)}）"
    message.transfer_addresses(event["from_address"], event["to_address"])
    sign = "-" if direction == "支出" else "+"
    for currency in ("TRX", "USDT"):
        if currency not in amounts:
            continue
        message.paragraph(f"💵交易 {currency}：{sign}{_asset_amount(amounts[currency], currency)}")
        balance = available.get(currency)
        if type(balance) is int and balance >= 0:
            message.paragraph(f"💵可用 {currency}：{_asset_amount(balance, currency)}")
    for field, consumed in resources.items():
        _resource_lines(message, field, delta=-consumed, available=available.get(field))
    return message.transaction(record["observed_at"], tx_id, label="变化时间")


def _asset_amount(sun: int, currency: str) -> str:
    return f"{format_sun(sun)} TRX" if currency == "TRX" else _amount(sun, currency)


def _resource_lines(
    message: _Notice, field: str, *, delta: int | None = None, available: int | None = None,
) -> None:
    metric = RESOURCE_METRICS[field][0]
    icon = "⚡" if field == "energy_available" else "🌐"
    if delta is not None:
        message.paragraph(f"{icon}变动{metric}：{delta:+d}")
    if type(available) is int and available >= 0:
        message.paragraph(f"{icon}可用{metric}：{available}")


def _sample(record: _Record, subscription: TronSubscription, alert: _Record) -> _Message | None:
    changes = resource_changes(alert.get("previous_value"), alert.get("current_value"))
    fields = record.get("resource_fields")
    if (
        alert.get("sampled_at") != record["observed_at"] or not isinstance(fields, list)
        or not fields or len(fields) > len(changes) or fields != [field for field in changes if field in fields]
    ):
        return None
    try:
        previous = datetime.fromisoformat(alert["previous_sampled_at"])
    except (KeyError, TypeError, ValueError):
        return None
    observed = datetime.fromisoformat(record["observed_at"])
    if timezone.is_naive(previous) or previous >= observed:
        return None

    if len(fields) == 1:
        field = fields[0]
        before, after = changes[field]
        action = "增加" if after > before else "减少"
        title = f"{RESOURCE_METRICS[field][0]} {action}"
    else:
        title = "能量与带宽 变化"
    message = _Notice(title)
    message.address("监听地址", subscription.address.address, blank_line=True)
    # 入队顺序用于校验旧记录，展示时先列变动量，再列可用量。
    display_fields = [field for field in ("bandwidth_available", "energy_available") if field in fields]
    for field in display_fields:
        before, after = changes[field]
        _resource_lines(message, field, delta=after - before)
    for field in display_fields:
        _resource_lines(message, field, available=changes[field][1])
    message.paragraph(f"⏰变化时间：{timezone.localtime(observed):%Y-%m-%d %H:%M:%S}")
    return message.with_button("查询地址详情", f"address/{subscription.address.address}")


def _approval_amount(state: _Record, previous: object) -> str:
    prefix = ""
    if state["amount_raw"] == "0":
        if (
            not isinstance(previous, dict) or not authorization_title(previous, state["owner_address"])
            or previous["amount_raw"] == "0" or approval_key(previous) != approval_key(state)
        ):
            return "授权额度：原额度未知"
        state = previous
        prefix = "- "
    # 仅主网 USDT 有已知精度，其他合约保留原始整数。
    if state["contract_address"] == DEFAULT_USDT_CONTRACT:
        return f"授权额度：{prefix}{_amount(int(state['amount_raw']), 'USDT')}"
    return f"授权额度（原始单位）：{prefix}{state['amount_raw']}"


def _balance_lines(message: _Notice, state: _Record) -> None:
    balances = state.get("balances")
    if not isinstance(balances, dict):
        balances = {}
    lines = []
    for currency in ("USDT", "TRX"):
        raw = balances.get(f"{currency.lower()}_sun")
        amount = "暂不可用"
        if isinstance(raw, str) and 0 < len(raw) <= 78 and raw.isascii() and raw.isdecimal():
            amount = _amount(int(raw), currency)
        lines.append(f"{currency} 余额：{amount}")
    if stamp := _time(balances.get("sampled_at")):
        lines.append(f"余额查询时间：{timezone.localtime(stamp):%Y-%m-%d %H:%M:%S}")
    message.paragraph("\n".join(lines))


def _time(raw: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None
    return stamp if timezone.is_aware(stamp) else None


def _signal_message(alert: _Record, state: _Record, remark: str) -> _Message | None:
    kind = alert["alert_type"]
    observed = _time(state.get("observed_at"))
    expires = _time(state.get("expires_at"))
    if (
        not observed or not expires or expires <= observed or expires <= timezone.now()
        or alert.get("block_number") is not None or alert.get("block_timestamp") is not None
        or not source_active(kind, observed)
    ):
        return None
    if kind == PENDING:
        tx_id = normalized_tx_id(alert.get("tx_id"))
        if (
            not tx_id or state.get("contract_address") != DEFAULT_USDT_CONTRACT
            or state.get("multisig_address") != MULTISIG_ADDRESS
        ):
            return None
        message = _Notice("USDT 冻结调用待打包")
        message.paragraph("节点交易池发现冻结提案提交请求，尚未上链，可能失效或执行失败。")
    else:
        message_id = state.get("message_id")
        if type(message_id) is not int or not 0 < message_id < 2**31 or alert.get("tx_id") != "":
            return None
        status = "报告已冻结" if kind == SENTINEL_RESULT else "冻结预警"
        message = _Notice(f"TRONSentinel {status}")
        message.paragraph("第三方群消息，尚未经本系统链上核实。请以主网 USDT 合约记录为准。")
    message.address("目标地址", alert["address_value"])
    if remark:
        message.paragraph(f"地址备注：{remark}")
    _balance_lines(message, state)
    if kind == PENDING:
        return message.transaction(state["observed_at"], tx_id, label="发现时间")
    message.paragraph(f"群消息时间：{timezone.localtime(observed):%Y-%m-%d %H:%M:%S}")
    return message.with_url("查看来源消息", f"https://t.me/TRONSentinel/{message_id}")


def freeze_message(alert: _Record, remark: str = "") -> _Message | None:
    """各渠道在预留发送前复查来源与过期状态，仅私聊传入当前备注。"""
    kind = alert.get("alert_type")
    state = alert.get("current_value")
    address = alert.get("address_value")
    if (
        kind not in FREEZE_ALERT_TYPES or not isinstance(state, dict)
        or not isinstance(address, str) or not is_valid_tron_address(address)
        or state.get("target_address") != address or alert.get("resolved_by_tx_id") or alert.get("superseded_by")
    ):
        return None
    if kind in EXTERNAL_TYPES:
        return _signal_message(alert, state, remark)
    proposed = kind == TronAlert.Type.USDT_FREEZE_PROPOSED
    tx_id = normalized_tx_id(alert.get("tx_id"))
    if (
        not tx_id or not _time(alert.get("block_timestamp"))
        or state.get("contract_address") != DEFAULT_USDT_CONTRACT
        or state.get("multisig_address") != MULTISIG_ADDRESS
        or (proposed and normalized_tx_id(state.get("submission_tx_id")) != tx_id)
    ):
        return None
    proposal_id = state.get("proposal_id")
    if (
        not isinstance(proposal_id, str) or len(proposal_id) > 78
        or not proposal_id.isascii() or not proposal_id.isdecimal()
        or int(proposal_id) >= 1 << 256 or str(int(proposal_id)) != proposal_id
    ):
        return None
    if proposed:
        message = _Notice("USDT 冻结预警")
        message.paragraph("⚠️ TRON 主网 USDT 管理多签已提交冻结提案。提交时尚未确认执行，提案可能不执行。")
    else:
        message = _Notice("USDT 冻结已执行")
        message.paragraph("该笔交易已将目标地址加入 TRON 主网 USDT 合约黑名单。")
    message.address("目标地址", address)
    if remark:
        message.paragraph(f"地址备注：{remark}")
    message.paragraph(f"提案编号：#{proposal_id}")
    _balance_lines(message, state)
    return message.transaction(alert["block_timestamp"], tx_id, label="提交时间" if proposed else "执行时间")


def _alert(record: _Record, subscription: TronSubscription, alert: _Record) -> _Message | None:
    address = subscription.address.address
    kind = record.get("alert_type")
    if (
        alert.get("alert_type") != kind or type(alert.get("address")) is not int
        or alert["address"] != subscription.address_id
        or alert.get("address_value") != address or not is_valid_tron_address(address)
    ):
        return None
    if kind == TronAlert.Type.RESOURCE_CHANGED:
        return _sample(record, subscription, alert)
    if kind in EXTERNAL_TYPES:
        state = alert.get("current_value")
        if not isinstance(state, dict) or state.get("observed_at") != record["observed_at"]:
            return None
        return freeze_message(alert, subscription.remark)
    if not _matches_transaction(record, alert):
        return None
    if kind in FREEZE_ALERT_TYPES:
        return freeze_message(alert, subscription.remark)

    state = alert.get("current_value")
    if kind == TronAlert.Type.PERMISSION_CHANGED:
        rows = permission_summary(alert.get("previous_value"), state)
        if not rows:
            return None
        message = _Notice("账户权限变动")
        message.address("监听地址", address)
        if rows[0][0] not in ("上次权限", "权限对比"):
            message.paragraph("📋对比基准：已保存的权限快照")
        for label, value in rows:
            signer, bracket, weight = value.partition("（")
            if bracket and is_valid_tron_address(signer):
                message.address(label, signer)
                message.append(f"\n{bracket}{weight}")
            else:
                message.paragraph(f"🔐{label}：{value}")
    elif kind == TronAlert.Type.AUTHORIZATION_CHANGED:
        title = authorization_title(state, address)
        if title is None:
            return None
        message = _Notice(title.removesuffix("提醒"))
        revoked = state["amount_raw"] == "0"
        message.address("监听地址", address, blank_line=revoked)
        message.address("合约地址", state["contract_address"], blank_line=revoked)
        message.address("被授权地址", state["spender_address"], blank_line=revoked)
        message.paragraph(f"💵{_approval_amount(state, alert.get('previous_value'))}")
    elif kind == TronAlert.Type.TRC10_TRANSFER:
        direction = trc10_direction(state, address)
        if direction is None:
            return None
        message = _Notice(f"TRC10 {direction}")
        message.transfer_addresses(state["from_address"], state["to_address"])
        message.paragraph(f"🪙代币 ID：{state['token_id']}")
        message.paragraph(f"💵转账数量（原始单位）：{state['amount_raw']}")
    else:
        return None
    return message.transaction(record["observed_at"], alert["tx_id"])
