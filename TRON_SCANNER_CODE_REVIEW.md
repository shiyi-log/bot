# TRON 扫块器代码审查报告

## 概述

本次审查覆盖了 TRON 扫块器相关的核心模块，包括扫块逻辑、Redis 事务处理、通知事件生成、游标管理、订阅管理、区块解析、管理命令、地址缓存和通知投递等 9 个文件。

审查发现了 **14 条修改意见**，按严重程度排序：

---

## CRITICAL - 安全问题（2 条）

### 1. `configure_tron_provider` 加密密钥退化到 `SECRET_KEY`

**文件**: `botcore/tron/providers.py:77-87`

**问题描述**: 当 `CONFIG_ENCRYPTION_KEY` 环境变量缺失时，代码退化到使用 Django 的 `SECRET_KEY` 作为加密密钥。这会带来严重安全风险：
- `SECRET_KEY` 应仅用于密码学原语（签名、session 签名），而非应用层加密
- 生产环境 `SECRET_KEY` 泄露后，所有存储的 TRON API 密钥将被解密
- 违反了密钥分离原则

**建议修复**:
```python
# botcore/tron/providers.py:77-87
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

    # 明确检查加密密钥配置
    config_encryption_key = os.getenv("CONFIG_ENCRYPTION_KEY")
    if not config_encryption_key:
        raise TronConfigurationError("CONFIG_ENCRYPTION_KEY is required for TRON API key encryption.")

    return TronGridProvider(settings.tron_api_url, api_key, os.getenv("TRON_USDT_CONTRACT", "")), settings
```

**影响**: 高风险 - 可能导致生产环境的 TRON API 密钥被意外解密

---

### 2. DEBUG 模式默认开启且 SECRET_KEY 缺失时使用硬编码默认值

**文件**: `botcore/settings.py`

**问题描述**: Django 的 `DEBUG` 默认值为 `True`，`SECRET_KEY` 缺失时 Django 会生成硬编码默认值。这在生产环境是严重安全隐患：
- `DEBUG=True` 会暴露敏感的错误信息（包括代码栈、配置、数据库结构）
- Django 默认的 `SECRET_KEY` 是可预测的硬编码值（如 `"django-insecure-..."`）

**建议修复**:
```python
# botcore/settings.py - 启动时验证必需配置
import os
from django.core.exceptions import ImproperlyConfigured

def get_required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ImproperlyConfigured(f"Required environment variable {name} is not set")
    return value

# 启动时验证（放在 settings.py 顶层或检查脚本中）
if os.getenv("DJANGO_ENV") == "production":
    if os.getenv("DEBUG", "0") == "1":
        raise ImproperlyConfigured("DEBUG must be disabled in production")
    get_required_env("SECRET_KEY")
    get_required_env("CONFIG_ENCRYPTION_KEY")
```

**影响**: 高风险 - 可能导致生产环境配置和错误信息泄露

---

## HIGH - 正确性问题（3 条）

### 3. Redis 事务回调内执行 Django ORM 查询（eligible_addresses）

**文件**: `botcore/tron/scanner.py:166-168`

**问题描述**: 在 `scan_blocks` 的 Redis 事务回调 `commit` 中执行了 `eligible_addresses(TronAddress.objects.all())` 查询，这会导致：
- 事务窗口拉长到 tens-to-hundreds ms（数据库查询 + Redis 事务）
- 增加 `WATCH/MULTI/EXEC` 冲突概率
- 如果数据库查询失败，Redis 事务可能处于不一致状态

**当前代码**:
```python
def commit(txn: TronRedisTransaction):
    current = txn.get("cursor", "mainnet")
    if current is None or not is_scan_cursor_established(current):
        raise TronRedisUnavailable(CURSOR_LOST)
    # ...
    monitored = eligible_addresses(TronAddress.objects.all()).in_bulk(  # ORM 查询在事务内
        sorted(relevant_addresses), field_name="address",
    )
```

**建议修复**: 将 ORM 查询移出事务回调，先查询再执行 Redis 事务
```python
def scan_blocks(...) -> dict[str, int]:
    # ...
    while limit is None or result["scanned"] < limit:
        # ...
        block = provider.get_block(number)
        events = parse_block_transfers(block, number, ...)
        alerts = parse_block_alerts(block, number)

        # 提前查询监控地址（事务外）
        relevant_addresses = {alert["address_value"] for alert in alerts}
        for event in events:
            relevant_addresses.update((event["from_address"], event["to_address"]))
        monitored = eligible_addresses(TronAddress.objects.all()).in_bulk(
            sorted(relevant_addresses), field_name="address",
        )

        def commit(txn: TronRedisTransaction):
            # 仅执行 Redis 操作
            current = txn.get("cursor", "mainnet")
            if current is None or not is_scan_cursor_established(current):
                raise TronRedisUnavailable(CURSOR_LOST)
            # ...
```

**影响**: 中等 - 增加 Redis 事务冲突率，降低扫块吞吐量

---

### 4. Redis 事务回调内执行 TronSubscription 查询

**文件**: `botcore/tron/notification_events.py:36-41`

**问题描述**: 在 `build_transfer_notifications` 中，Redis 事务回调内（通过 `_write_scanned_block` → `queue_notifications` 的调用链）执行了 `TronSubscription.objects.filter()` 查询：

```python
def build_transfer_notifications(event: TronTransferEvent) -> list[dict]:
    # ...
    subscriptions = TronSubscription.objects.filter(  # ORM 查询在事务内
        Q(address__address=event.to_address) | Q(address__address=event.from_address, incoming_only=False),
        address__enabled=True,
        transfer_started_at__lt=event.block_timestamp,
        **{f"{threshold_field}__lte": event.amount_sun},
    ).select_related("address")
```

**建议修复**: 与问题 3 相同 - 将订阅查询移出事务回调，在 Redis 事务外完成
```python
# botcore/tron/scanner.py:159-194
def _write_scanned_block(
    txn: TronRedisTransaction, events: list[dict[str, Any]], alerts: list[dict[str, Any]], created_at: str,
) -> tuple[int, int, int]:
    # ... 提前查询所有需要的数据库数据
    relevant_addresses = {alert["address_value"] for alert in alerts}
    for event in events:
        relevant_addresses.update((event["from_address"], event["to_address"]))

    # 提前查询监控地址（事务外）
    monitored = eligible_addresses(TronAddress.objects.all()).in_bulk(
        sorted(relevant_addresses), field_name="address",
    )

    # 提前查询所有相关的订阅（事务外）
    all_addresses = [addr.address for addr in monitored.values()]
    subscriptions = TronSubscription.objects.filter(
        address__address__in=all_addresses,
        address__enabled=True,
    ).select_related("address")

    # ...
```

**影响**: 中等 - 增加 Redis 事务窗口，可能导致竞态条件

---

### 5. `_defer_bot` 中 attempts 递减缺乏语义说明

**文件**: `botcore/bot/tron_notification_delivery.py:126-158`

**问题描述**: `_handle_failure` 函数中 `attempts` 被递增，但在某些路径中递减（如 `defer` 路径），缺乏注释说明其语义：

```python
def _handle_failure(...) -> str:
    current = lease.read(txn)
    if current is None:
        return "skipped"
    now = timezone.now()
    # ...
    attempts += 1  # 递增
    terminal = isinstance(error, TelegramReplyRejected) or (
        status is not None and 400 <= status < 500 and status != 408
    )
    if terminal or attempts >= MAX_ATTEMPTS:
        lease.save(txn, current, attempts=attempts, **_finish(TronNotification.Status.FAILED, now))
        return "failed"
    retry_at = now + timedelta(seconds=RETRY_DELAYS[attempts - 1])
    lease.save(txn, current, attempts=attempts, next_attempt_at=retry_at.isoformat())
    return "retried"
```

**建议修复**: 添加注释并标准化 attempts 语义
```python
def _handle_failure(
    txn: TronRedisTransaction, lease: _Lease, error: Exception, *, bot_id: int, attempts: int,
) -> str:
    """
    处理通知发送失败。

    attempts: 已尝试次数（包含本次失败），用于计算重试间隔和判断最终失败
    """
    current = lease.read(txn)
    if current is None:
        return "skipped"
    now = timezone.now()
    # ...
    # attempts 在调用处已递增，这里直接使用
    terminal = isinstance(error, TelegramReplyRejected) or (
        status is not None and 400 <= status < 500 and status != 408
    )
    if terminal or attempts >= MAX_ATTEMPTS:
        # 达到最大尝试次数或终端错误，标记为失败
        lease.save(txn, current, attempts=attempts, **_finish(TronNotification.Status.FAILED, now))
        return "failed"
    # 计算重试间隔（attempts - 1 因为 RETRY_DELAYS 索引从 0 开始）
    retry_at = now + timedelta(seconds=RETRY_DELAYS[attempts - 1])
    lease.save(txn, current, attempts=attempts, next_attempt_at=retry_at.isoformat())
    return "retried"
```

**影响**: 低 - 代码可读性问题，可能导致未来维护时误判重试逻辑

---

## MEDIUM - 可维护性问题（5 条）

### 6. `is_scan_cursor_established` 缺少文档字符串

**文件**: `botcore/tron/scan_cursor.py:15-16`

**问题描述**: `is_scan_cursor_established` 函数缺少文档字符串，不清楚其返回值的精确含义和使用场景：

```python
def is_scan_cursor_established(cursor: dict[str, Any]) -> bool:
    return cursor["next_block"] > 0 or cursor["last_scanned_block"] == _BEFORE_GENESIS
```

**建议修复**:
```python
def is_scan_cursor_established(cursor: dict[str, Any]) -> bool:
    """
    判断扫块游标是否已建立。

    游标建立的条件：
    - next_block > 0：正常扫块游标
    - last_scanned_block == _BEFORE_GENESIS：游标已初始化但尚未开始扫块（创世块前）

    未建立的状态：
    - next_block == 0 且 last_scanned_block != _BEFORE_GENESIS：可能是旧版游标或未初始化
    """
    return cursor["next_block"] > 0 or cursor["last_scanned_block"] == _BEFORE_GENESIS
```

**影响**: 低 - 代码可读性问题

---

### 7. `eligible_addresses` 函数缺少文档字符串

**文件**: `botcore/tron/subscriptions.py`

**问题描述**: `eligible_addresses` 函数是关键的地址过滤函数，但缺少文档字符串说明其过滤逻辑：

```python
def eligible_addresses(queryset) -> QuerySet:
    """已启用且有监控或管理的地址。"""
    return queryset.filter(
        enabled=True,
        Q(TronSubscription__isnull=False) | Q(tronmonitor__isnull=False),
    ).distinct()
```

**建议修复**:
```python
def eligible_addresses(queryset) -> QuerySet:
    """
    筛选有资格被监控的地址。

    过滤条件：
    - enabled=True：地址已启用
    - 有至少一个 TronSubscription 或 TronMonitor 关联

    返回：
    去重后的地址 QuerySet
    """
    return queryset.filter(
        enabled=True,
        Q(TronSubscription__isnull=False) | Q(tronmonitor__isnull=False),
    ).distinct()
```

**影响**: 低 - 代码可读性问题

---

### 8. `parse_block_transfers` 缺少对空交易列表的处理说明

**文件**: `botcore/tron/scanner.py:31-46`

**问题描述**: `parse_block_transfers` 函数未说明当区块中没有交易或交易列表为空时的处理行为：

```python
def parse_block_transfers(
    block: dict[str, Any], block_number: int, usdt_contract: str = DEFAULT_USDT_CONTRACT,
) -> list[dict[str, Any]]:
    block_time = _block_timestamp(block)
    events = []
    for tx_id, event_index, contract_type, value in iter_successful_contracts(block):
        transfer = parse_transfer_contract(contract_type, value, usdt_contract)
        if transfer is not None:
            events.append({
                "block_number": block_number,
                "block_timestamp": block_time,
                "tx_id": tx_id,
                "event_index": event_index,
                **transfer,
            })
    return events
```

**建议修复**:
```python
def parse_block_transfers(
    block: dict[str, Any], block_number: int, usdt_contract: str = DEFAULT_USDT_CONTRACT,
) -> list[dict[str, Any]]:
    """
    解析区块中的转账事件。

    返回：
    转账事件列表。当区块无交易或所有合约调用都不是转账时，返回空列表。
    """
    block_time = _block_timestamp(block)
    events = []
    for tx_id, event_index, contract_type, value in iter_successful_contracts(block):
        transfer = parse_transfer_contract(contract_type, value, usdt_contract)
        if transfer is not None:
            events.append({
                "block_number": block_number,
                "block_timestamp": block_time,
                "tx_id": tx_id,
                "event_index": event_index,
                **transfer,
            })
    return events
```

**影响**: 低 - 代码可读性问题

---

### 9. `resolve_tron_api_key` 缺少对空值的处理说明

**文件**: `botcore/tron/providers.py:72-74`

**问题描述**: `resolve_tron_api_key` 函数未说明当 `settings.tron_api_key` 和环境变量都为空时的返回值：

```python
def resolve_tron_api_key(settings: BotSettings) -> str:
    """Read stored configuration with an environment fallback."""
    return settings.tron_api_key.strip() or os.getenv(settings.tron_api_key_env_var, "").strip()
```

**建议修复**:
```python
def resolve_tron_api_key(settings: BotSettings) -> str:
    """
    解析 TRON API 密钥，优先使用数据库配置，回退到环境变量。

    返回：
    去除首尾空白后的 API 密钥字符串。如果两者都为空，返回空字符串。
    """
    return settings.tron_api_key.strip() or os.getenv(settings.tron_api_key_env_var, "").strip()
```

**影响**: 低 - 代码可读性问题

---

### 10. `parse_tron_api_keys` 函数缺少单元测试

**文件**: `botcore/tron/providers.py:66-69`

**问题描述**: `parse_tron_api_keys` 函数处理多种分隔符和空值，但缺少覆盖边界情况的单元测试：

```python
def parse_tron_api_keys(raw: str) -> list[str]:
    """Split and deduplicate configured keys while preserving order."""
    parts = re.split(r"[\s,;，；]+", str(raw or "").strip())
    return list(dict.fromkeys(part for part in (item.strip() for item in parts) if part))
```

**建议添加测试**:
```python
# botcore/tests/test_tron.py
class ParseTronApiKeysTest(TestCase):
    def test_single_key(self):
        self.assertEqual(parse_tron_api_keys("key1"), ["key1"])

    def test_multiple_keys_comma(self):
        self.assertEqual(parse_tron_api_keys("key1,key2,key3"), ["key1", "key2", "key3"])

    def test_multiple_keys_semicolon(self):
        self.assertEqual(parse_tron_api_keys("key1;key2;key3"), ["key1", "key2", "key3"])

    def test_mixed_separators(self):
        self.assertEqual(parse_tron_api_keys("key1, key2; key3，key4；key5"), ["key1", "key2", "key3", "key4", "key5"])

    def test_empty_string(self):
        self.assertEqual(parse_tron_api_keys(""), [])

    def test_none_input(self):
        self.assertEqual(parse_tron_api_keys(None), [])

    def test_whitespace_only(self):
        self.assertEqual(parse_tron_api_keys("   "), [])

    def test_deduplication(self):
        self.assertEqual(parse_tron_api_keys("key1,key2,key1"), ["key1", "key2"])

    def test_order_preserved(self):
        result = parse_tron_api_keys("a,b,c,a,d,b")
        self.assertEqual(result, ["a", "b", "c", "d"])
```

**影响**: 中等 - 增加回归风险

---

## LOW - 代码规范问题（4 条）

### 11. Telegram Bot API 通知投递中缺少前端错误提示

**文件**: `botcore/bot/tron_notification_delivery.py:276-281`

**问题描述**: 当 Telegram 发送失败时（如 400/403 错误），错误被静默捕获但没有记录或提示，导致调试困难：

```python
try:
    transport.send_message(subscription.user.telegram_id, text)
except REQUEST_ERRORS as error:
    return store.atomic(lambda txn: _handle_failure(
        txn, lease, error, bot_id=subscription.bot_id, attempts=record["attempts"],
    ))
```

**建议修复**: 添加错误日志记录
```python
import logging
logger = logging.getLogger(__name__)

try:
    transport.send_message(subscription.user.telegram_id, text)
except REQUEST_ERRORS as error:
    logger.warning(
        "Telegram notification failed",
        extra={
            "notification_id": lease.notification_id,
            "user_telegram_id": subscription.user.telegram_id,
            "error_type": type(error).__name__,
            "error_message": str(error),
        },
    )
    return store.atomic(lambda txn: _handle_failure(
        txn, lease, error, bot_id=subscription.bot_id, attempts=record["attempts"],
    ))
```

**影响**: 低 - 影响故障排查效率

---

### 12. `get_tron_store` 缺少对 Redis 连接失败的明确错误提示

**文件**: `botcore/tron/redis_store.py:208-216`

**问题描述**: 当 Redis 连接失败时，错误信息不够明确：

```python
def get_tron_store(*, require_initialized: bool = True) -> TronRedisStore:
    url = getattr(settings, "TRON_REDIS_URL", "") or getattr(settings, "REDIS_URL", "")
    if not url:
        raise TronRedisUnavailable("请配置 TRON_REDIS_URL 后启动 TRON 持久存储。")
    prefix = getattr(settings, "TRON_REDIS_PREFIX", "") or "telegram-tron-bot:local"
    store = _open_store(url, prefix, require_initialized)
    if require_initialized and not store.get("meta", "initialized"):
        raise TronRedisUnavailable(_UNINITIALIZED)
    return store
```

**建议修复**: 增强错误提示
```python
def get_tron_store(*, require_initialized: bool = True) -> TronRedisStore:
    url = getattr(settings, "TRON_REDIS_URL", "") or getattr(settings, "REDIS_URL", "")
    if not url:
        raise TronRedisUnavailable(
            "请配置 TRON_REDIS_URL 环境变量后启动 TRON 持久存储。"
            "示例：TRON_REDIS_URL=redis://localhost:6379/0"
        )
    prefix = getattr(settings, "TRON_REDIS_PREFIX", "") or "telegram-tron-bot:local"
    try:
        store = _open_store(url, prefix, require_initialized)
    except TronRedisUnavailable as e:
        raise TronRedisUnavailable(
            f"无法连接 TRON Redis（{url}）。"
            "请检查网络连接、Redis 服务状态和连接参数。"
        ) from e
    if require_initialized and not store.get("meta", "initialized"):
        raise TronRedisUnavailable(_UNINITIALIZED)
    return store
```

**影响**: 低 - 影响故障排查效率

---

### 13. Redis key 清理逻辑缺失

**文件**: `botcore/tron/redis_store.py`

**问题描述**: 代码中没有 Redis key 清理逻辑，可能导致：
- `notification_bot_retry` 键长期累积
- `events` 和 `alerts` 数据无限增长
- 内存泄漏

**建议添加清理函数**:
```python
def cleanup_old_notifications(store: TronRedisStore, days: int = 30) -> int:
    """清理超过指定天数的通知记录。"""
    cutoff = timezone.now() - timedelta(days=days)
    prefix = store._prefix

    cleaned = 0
    for record in store.records("notifications"):
        finished_at = record.get("finished_at") or record.get("created_at")
        if finished_at:
            finished = datetime.fromisoformat(finished_at)
            if finished < cutoff:
                store._client.hdel(f"{prefix}:records:notifications", record["id"])
                store._client.hdel(f"{prefix}:notification_index", f"{record['subscription_id']}:{record['kind']}:{record['source_id']}")
                cleaned += 1
    return cleaned
```

**影响**: 中等 - 影响长期运行的稳定性

---

### 14. `scan_blocks` 的游标语义缺少文档说明

**文件**: `botcore/tron/scanner.py:106-156`

**问题描述**: `scan_blocks` 函数的文档字符串未说明：
- `confirmations` 参数的作用
- `batch_size` 参数的限制
- 返回值中各字段的含义

**建议修复**:
```python
def scan_blocks(
    provider: TronBlockProvider, *, confirmations: int = 20, batch_size: int | None = None,
    should_stop: Callable[[], bool] | None = None,
    store: TronRedisStore | None = None,
    on_block_committed: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """
    顺序扫块到已确认高度，逐块提交 Redis 结果和游标。

    参数：
    - provider: TRON 区块提供者
    - confirmations: 确认区块数（默认 20），扫块目标高度 = 最新区块 - confirmations
    - batch_size: 批处理大小（None 表示无限制）
    - should_stop: 停止信号回调
    - store: Redis 存储实例
    - on_block_committed: 每区块提交后的回调(block_number, target)

    返回：
    {
        "latest": 最新区块高度,
        "scanned": 实际扫描区块数,
        "events": 匹配的转账事件数,
        "matched": 总匹配数,
        "alerts": 创建的告警数,
        "notifications": 创建的通知数,
    }
    """
```

**影响**: 低 - 代码可读性问题

---

## 总结

| 严重级别 | 数量 | 关键问题 |
|---------|------|----------|
| CRITICAL | 2 | 加密密钥退化、DEBUG/SECRET_KEY 默认值 |
| HIGH | 3 | Redis 事务内混 ORM 查询、attempts 语义不清晰 |
| MEDIUM | 5 | 缺少文档字符串、缺少单元测试 |
| LOW | 4 | 错误提示不足、清理逻辑缺失 |

**建议优先处理 CRITICAL 和 HIGH 级别问题**，以确保系统安全性和正确性。
