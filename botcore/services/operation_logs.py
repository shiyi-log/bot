from django.db import transaction
from django.db.models import F

from botcore.models import OperationLog, OperationLogSettings
from botcore.modules import module_enabled


MAX_OPERATION_LOG_ENTRIES = 1000


def get_log_settings() -> OperationLogSettings:
    """读取日志配置，首次读取时使用模型默认值。"""
    return OperationLogSettings.objects.filter(pk=1).first() or OperationLogSettings()


def get_tron_scan_log_enabled() -> bool:
    """读取扫块控制台日志开关，尚未保存配置时默认开启。"""
    if not module_enabled("logs"):
        return False
    enabled = OperationLogSettings.objects.filter(pk=1).values_list("tron_scan_log_enabled", flat=True).first()
    return enabled if enabled is not None else True


def update_log_settings(
    *, operation_log_enabled: bool | None = None, tron_scan_log_enabled: bool | None = None,
) -> OperationLogSettings:
    """保存已提供的开关，并返回本次写入时的配置。"""
    fields = {}
    if operation_log_enabled is not None:
        fields["operation_log_enabled"] = operation_log_enabled
    if tron_scan_log_enabled is not None:
        fields["tron_scan_log_enabled"] = tron_scan_log_enabled

    settings, created = OperationLogSettings.objects.get_or_create(pk=1, defaults=fields)
    if created:
        return settings

    with transaction.atomic():
        # 先按字段写入并取得写锁，避免独立提交的开关相互覆盖。
        selected = OperationLogSettings.objects.filter(pk=1)
        selected.update(**fields)
        return selected.get()


def record_operation_log(*, resource: str, action: str, status_code: int, duration_ms: int) -> bool:
    """开启时写入脱敏操作并裁剪历史，返回本次是否已记录。"""
    resource = OperationLog.Resource(resource)
    action = OperationLog.Action(action)
    settings, _ = OperationLogSettings.objects.get_or_create(pk=1)
    if not settings.operation_log_enabled:
        return False

    with transaction.atomic():
        # 先取得数据库写锁并复查开关，让开关、写入和裁剪跨进程串行。
        enabled = OperationLogSettings.objects.filter(pk=1, operation_log_enabled=True).update(
            operation_log_enabled=F("operation_log_enabled"),
        )
        if not enabled or not module_enabled("logs"):
            return False
        OperationLog.objects.create(
            resource=resource,
            action=action,
            status_code=status_code,
            duration_ms=duration_ms,
        )
        cutoff = OperationLog.objects.values_list("pk", flat=True)[MAX_OPERATION_LOG_ENTRIES:].first()
        if cutoff is not None:
            OperationLog.objects.filter(pk__lte=cutoff).delete()
    return True
