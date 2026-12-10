from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from botcore.api.tron.serializers import TronAddressSerializer, TronAlertSerializer, TronTransferEventSerializer
from botcore.models import TronAddress, TronAlert, TronTransferEvent
from botcore.tron.monitoring import TronAddressChanged, TronSnapshotFetchError, check_address
from botcore.tron.providers import TronConfigurationError, configure_tron_provider
from botcore.tron.subscriptions import delete_managed_addresses


class TronAddressViewSet(viewsets.ModelViewSet):
    queryset = TronAddress.objects.all()
    serializer_class = TronAddressSerializer
    filterset_fields = ["enabled", "status"]
    search_fields = ["address", "label"]
    ordering_fields = ["created_at", "updated_at", "last_checked_at", "balance_sun"]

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
        return Response(self.get_serializer(address).data)


class TronTransferEventViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TronTransferEvent.objects.all()
    serializer_class = TronTransferEventSerializer
    filterset_fields = ["currency", "block_number", "from_address", "to_address"]
    search_fields = ["tx_id", "from_address", "to_address", "contract_address"]
    ordering_fields = ["block_number", "block_timestamp", "created_at"]


class TronAlertViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TronAlert.objects.select_related("address")
    serializer_class = TronAlertSerializer
    filterset_fields = ["alert_type", "address", "block_number"]
    search_fields = ["tx_id", "address__address", "address__label"]
    ordering_fields = ["created_at", "block_number"]
