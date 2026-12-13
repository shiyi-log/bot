from datetime import datetime

from django.conf import settings
from django.utils.dateparse import parse_datetime
from django_filters.constants import EMPTY_VALUES
from django_filters.rest_framework import DjangoFilterBackend
from django_filters.utils import translate_validation
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotFound
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.response import Response

from botcore.api.backoffice_permissions import require_backoffice_fields
from botcore.api.tron.serializers import TronAddressSerializer, TronAlertSerializer, TronTransferEventSerializer
from botcore.models import TronAddress, TronAlert, TronTransferEvent
from botcore.tron.monitoring import TronAddressChanged, TronSnapshotFetchError, check_address
from botcore.tron.providers import TronConfigurationError, configure_tron_provider
from botcore.tron.redis_store import TronRedisUnavailable, get_tron_store
from botcore.tron.subscriptions import delete_managed_addresses
from botcore.tron.transaction_indexes import normalized_tx_id


class TronAddressViewSet(viewsets.ModelViewSet):
    backoffice_permissions = {
        "list": "tron.read", "retrieve": "tron.read", "create": "tron.operate",
        "partial_update": "tron.operate", "check": "tron.operate",
        "update": "tron.manage", "destroy": "tron.manage",
    }
    queryset = TronAddress.objects.all()
    serializer_class = TronAddressSerializer
    filterset_fields = ["enabled", "status"]
    search_fields = ["address", "label"]
    ordering_fields = ["created_at", "updated_at", "last_checked_at", "balance_sun"]

    def create(self, request, *args, **kwargs):
        require_backoffice_fields(request, "tron.manage", frozenset({"address", "label", "enabled"}))
        return super().create(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        require_backoffice_fields(request, "tron.manage", frozenset({"label", "enabled"}))
        return super().partial_update(request, *args, **kwargs)

    def perform_destroy(self, instance: TronAddress) -> None:
        delete_managed_addresses(self.get_queryset().filter(pk=instance.pk))

    @action(detail=True, methods=["post"])
    def check(self, request, pk=None):
        try:
            provider, _ = configure_tron_provider()
        except TronConfigurationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            address = check_address(self.get_object(), provider)
        except TronAddressChanged as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except TronSnapshotFetchError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        except TronRedisUnavailable:
            raise _TronStorageUnavailable() from None
        return Response(self.get_serializer(address).data)


class _TronStorageUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "TRON 数据存储暂时不可用。"
    default_code = "tron_storage_unavailable"


def _search_value(instance, field: str) -> str:
    for name in field.split("__"):
        instance = getattr(instance, name)
    return str(instance).casefold()


def _ordering_key(instance, field: str):
    value = getattr(instance, field)
    return value is not None, value


class _TronHistoryViewSet(viewsets.ReadOnlyModelViewSet):
    """使用原有筛选器、分页器和序列化器呈现 Redis 历史记录。"""

    backoffice_permissions = "tron.read"

    @property
    def uses_redis(self) -> bool:
        return bool(settings.TRON_REDIS_URL)

    def _read_redis(self, pk: int | None = None):
        try:
            store = get_tron_store()
            if pk is None:
                records = store.records(self.collection)
            else:
                record = store.get(self.collection, pk)
                records = [record] if record is not None else []
            return self._as_models(records)
        except (TronRedisUnavailable, TypeError, ValueError, KeyError):
            raise _TronStorageUnavailable() from None

    def _model_attributes(self, record):
        attrs = {field: record[field] for field in self.record_fields}
        for field in ("block_timestamp", "created_at"):
            if isinstance(attrs[field], str):
                attrs[field] = parse_datetime(attrs[field])
        return attrs

    def _as_models(self, records):
        model = self.queryset.model
        return [model(**self._model_attributes(record)) for record in records]

    def _redis_search_values(self, row):
        return [_search_value(row, field) for field in self.search_fields]

    def _filter_redis(self, rows):
        queryset = self.get_queryset()
        filterset = DjangoFilterBackend().get_filterset(self.request, queryset, self)
        if not filterset.is_valid():
            raise translate_validation(filterset.errors)
        for field, value in filterset.form.cleaned_data.items():
            if value not in EMPTY_VALUES:
                rows = [row for row in rows if getattr(row, field) == value]

        terms = [term.casefold() for term in SearchFilter().get_search_terms(self.request)]
        if terms:
            matched = []
            for row in rows:
                values = self._redis_search_values(row)
                if all(any(term in value for value in values) for term in terms):
                    matched.append(row)
            rows = matched

        ordering = OrderingFilter().get_ordering(self.request, queryset, self) or queryset.model._meta.ordering
        # 先以编号打破并列，避免 Redis 哈希的遍历顺序影响翻页。
        rows.sort(key=lambda row: row.pk)
        for term in reversed(ordering):
            field = term.removeprefix("-")
            rows.sort(key=lambda row: _ordering_key(row, field), reverse=term.startswith("-"))
        return rows

    def list(self, request, *args, **kwargs):
        if not self.uses_redis:
            return super().list(request, *args, **kwargs)
        rows = self._filter_redis(self._read_redis())
        page = self.paginate_queryset(rows)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(rows, many=True).data)

    def get_object(self):
        if not self.uses_redis:
            return super().get_object()
        try:
            pk = int(self.kwargs[self.lookup_url_kwarg or self.lookup_field])
        except (TypeError, ValueError):
            raise NotFound() from None
        rows = self._filter_redis(self._read_redis(pk))
        if not rows:
            raise NotFound()
        self.check_object_permissions(self.request, rows[0])
        return rows[0]


class TronTransferEventViewSet(_TronHistoryViewSet):
    queryset = TronTransferEvent.objects.all()
    collection = "events"
    serializer_class = TronTransferEventSerializer
    record_fields = TronTransferEventSerializer.Meta.fields
    filterset_fields = ["currency", "block_number", "from_address", "to_address"]
    search_fields = ["tx_id", "from_address", "to_address", "contract_address"]
    ordering_fields = ["block_number", "block_timestamp", "created_at"]


def _sample_time(value: object) -> datetime | None:
    # 旧提醒可能没有采样时间，不能用当前地址的最近检查时间补写。
    try:
        return parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        return None


class TronAlertViewSet(_TronHistoryViewSet):
    queryset = TronAlert.objects.select_related("address")
    collection = "alerts"
    serializer_class = TronAlertSerializer
    record_fields = (
        "id", "alert_type", "block_number", "block_timestamp", "tx_id",
        "event_index", "previous_value", "current_value", "created_at",
    )
    filterset_fields = ["alert_type", "address", "block_number"]
    search_fields = ["tx_id", "address__address", "address__label"]
    ordering_fields = ["created_at", "block_number"]

    def _redis_search_values(self, row):
        values = super()._redis_search_values(row)
        if row.sample_transaction:
            values.append(row.sample_transaction["tx_id"].casefold())
        return values

    def _as_models(self, records):
        addresses = TronAddress.objects.only("address", "label").in_bulk({record["address"] for record in records})
        rows = []
        for record in records:
            address = addresses.get(record["address"])
            if address is None:
                continue
            saved_label = record.get("address_label") or ""
            use_saved_label = not address.label.strip() and address.label != saved_label
            if address.address != record["address_value"] or use_saved_label:
                # 只给当前提醒回退到当时的备注，避免修改同一地址多条提醒共用的实例。
                address = TronAddress(pk=address.pk, address=record["address_value"], label=saved_label)
            alert = TronAlert(address=address, **self._model_attributes(record))
            alert.sample_transaction = None
            if alert.alert_type == TronAlert.Type.RESOURCE_CHANGED:
                alert.previous_sampled_at = _sample_time(record.get("previous_sampled_at"))
                alert.sampled_at = _sample_time(record.get("sampled_at"))
                sample = record.get("sample_transaction")
                if isinstance(sample, dict) and normalized_tx_id(sample.get("tx_id")):
                    height = sample.get("block_number")
                    alert.sample_transaction = {
                        "tx_id": sample["tx_id"],
                        "block_number": height if type(height) is int and height > 0 else None,
                        "block_timestamp": _sample_time(sample.get("block_timestamp")),
                    }
            rows.append(alert)
        return rows
