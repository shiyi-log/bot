"""Read account snapshots and persist monitoring results and resource changes."""

import urllib.error
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from botcore.models import TronAddress, TronAlert
from botcore.tron.notification_events import enqueue_resource_notifications
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.providers import TronProvider, TronSnapshot
from botcore.tron.subscriptions import eligible_addresses


class TronAddressChanged(Exception):
    """The address selected for a snapshot changed before it could be saved."""


class TronSnapshotFetchError(Exception):
    """The provider failed to return a snapshot."""


def _current_address(monitored: TronAddress, *, require_enabled: bool) -> TronAddress:
    selected = TronAddress.objects.filter(pk=monitored.pk, address=monitored.address)
    if require_enabled:
        selected = eligible_addresses(selected)
    reserve_sqlite_write(selected, "last_checked_at")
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
    """Refresh enabled addresses and report independently handled outcomes."""
    result = {"checked": 0, "updated": 0, "errors": 0}
    # Finish the database read before calling the provider or acquiring write locks.
    for monitored in eligible_addresses().only("address"):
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
                alert = TronAlert.objects.create(
                    address=current,
                    alert_type=TronAlert.Type.RESOURCE_CHANGED,
                    previous_value=previous_resources,
                    current_value=snapshot.resource_state,
                )
                if current.enabled:
                    enqueue_resource_notifications(
                        alert, previous_sampled_at=current.resource_sampled_at, sampled_at=checked_at,
                    )
            current.resource_snapshot = snapshot.resource_state
            current.resource_sampled_at = checked_at
            fields.extend(["resource_snapshot", "resource_sampled_at"])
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
