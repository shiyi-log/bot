"""提取账户权限变动，消息只列出经过校验的签名地址和发生变化的配置。"""

from collections.abc import Iterator
from dataclasses import dataclass

from botcore.tron.address_lookup import telegram_text_length
from botcore.tron.addresses import is_valid_tron_address


@dataclass(frozen=True)
class _Permission:
    threshold: int
    weights: dict[str, int]
    operations: str
    name: str


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 1 << 63


def _roles(snapshot: object) -> dict[str, _Permission]:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("active_permissions", []), list):
        return {}
    entries = [("所有者", snapshot.get("owner_permission", {})), ("见证人", snapshot.get("witness_permission", {}))]
    for index, active in enumerate(snapshot.get("active_permissions", []), start=2):
        if not isinstance(active, dict) or type(active.get("id", 0)) is not int:
            return {}
        # 合约中的活跃权限可能省略编号，归一化后为零，此时按权限列表的顺序对应。
        identifier = active.get("id") or index
        if not _positive(identifier):
            return {}
        entries.append((f"活跃权限 #{identifier}", active))

    roles = {}
    for label, entry in entries:
        if entry == {} and label in ("所有者", "见证人"):
            continue
        if label in roles or not isinstance(entry, dict) or not _positive(entry.get("threshold")):
            return {}
        keys = entry.get("keys", [])
        operations = entry.get("operations", "")
        name = entry.get("permission_name", "")
        if not isinstance(keys, list) or not isinstance(operations, str) or not isinstance(name, str):
            return {}
        weights = {}
        for key in keys:
            if not isinstance(key, dict) or not _positive(key.get("weight")):
                return {}
            address = key.get("address")
            if not isinstance(address, str) or not is_valid_tron_address(address) or address in weights:
                return {}
            weights[address] = key["weight"]
        roles[label] = _Permission(entry["threshold"], weights, operations.lower(), name)
    return roles


def _signer_changes(label: str, old: _Permission | None, role: _Permission, first: bool) -> Iterator[tuple[str, str]]:
    # 旧快照可能只保存阈值。名单一端缺失时，不能推断所有签名人都被移除或重新加入。
    if old and bool(old.weights) != bool(role.weights):
        yield label, "签名信息不完整，无法比较签名人"
        return
    weights = old.weights if old else {}
    for address, weight in role.weights.items():
        if address not in weights:
            action = "签名地址" if first else "新增签名"
            yield f"{label}{action}", f"{address}（权重 {weight}）"
        elif weight != weights[address]:
            yield f"{label}签名权重", f"{address}（{weights[address]} → {weight}）"
    for address, weight in weights.items():
        if address not in role.weights:
            yield f"{label}移除签名", f"{address}（权重 {weight}）"


def _changes(before: dict[str, _Permission], after: dict[str, _Permission]) -> Iterator[tuple[str, str]]:
    if not before:
        yield "上次权限", "暂无快照"
    for label, role in after.items():
        old = before.get(label)
        if not before:
            yield f"{label}阈值", str(role.threshold)
        elif old is None:
            yield label, f"新增，阈值 {role.threshold}"
        elif old.threshold != role.threshold:
            yield f"{label}阈值", f"{old.threshold} → {role.threshold}"
        yield from _signer_changes(label, old, role, first=not before)
        if old and old.operations != role.operations:
            yield label, "操作范围已变更"
        if old and old.name != role.name:
            yield label, "名称已变更"
    for label in before:
        if label not in after:
            yield label, "已移除"


def permission_summary(previous: object, current: object) -> list[tuple[str, str]]:
    """仅比较可用快照，按完整字段截断，给其余提醒内容留出空间。"""
    after = _roles(current)
    if not after:
        return []
    rows = []
    used = 0
    for label, text in _changes(_roles(previous), after):
        used += telegram_text_length(f"{label}：{text}\n")
        if used > 950 or len(rows) == 12:
            rows.append(("更多权限", "部分内容已省略，请查看交易详情"))
            break
        rows.append((label, text))
    # 首次扫到权限交易时，账户检查可能已经采到交易之后的状态。
    return rows or [("权限对比", "与已保存快照一致")]
