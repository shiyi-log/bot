from rest_framework import serializers

from botcore.models import TronAddress, TronAlert, TronTransferEvent
from botcore.tron.addresses import is_valid_tron_address


class TronAddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = TronAddress
        fields = [
            "id", "address", "label", "enabled", "balance_sun", "usdt_balance_sun", "last_transaction_id",
            "status", "last_error", "last_checked_at", "created_at", "updated_at",
        ]
        read_only_fields = [
            "balance_sun", "usdt_balance_sun", "last_transaction_id", "status", "last_error",
            "last_checked_at", "created_at", "updated_at",
        ]

    def update(self, instance, validated_data):
        # Monitoring owns the snapshot fields and can update them after DRF loads the row.
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save(update_fields=[*validated_data, "updated_at"])
        instance.refresh_from_db()
        return instance

    def validate_address(self, value):
        value = value.strip()
        if not is_valid_tron_address(value):
            raise serializers.ValidationError("Invalid TRON Base58Check address.")
        return value


class TronTransferEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = TronTransferEvent
        fields = [
            "id", "block_number", "block_timestamp", "tx_id", "event_index", "currency",
            "contract_address", "from_address", "to_address", "amount_sun", "created_at",
        ]
        read_only_fields = fields


class TronAlertSerializer(serializers.ModelSerializer):
    address_value = serializers.CharField(source="address.address", read_only=True)
    address_label = serializers.CharField(source="address.label", read_only=True)

    class Meta:
        model = TronAlert
        fields = [
            "id", "address", "address_value", "address_label", "alert_type",
            "block_number", "block_timestamp", "tx_id", "event_index", "previous_value",
            "current_value", "created_at",
        ]
        read_only_fields = fields
