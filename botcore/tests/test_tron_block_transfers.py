from django.test import SimpleTestCase

from botcore.tron.addresses import hex_to_address
from botcore.tron.scanner import parse_block_alerts, parse_block_transfers


OWNER = "41" + "00" * 20
RECIPIENT = "41" + "01" * 20
TOKEN = "41" + "02" * 20
MAX_STORED = (1 << 63) - 1


def native(amount):
    return {"type": "TransferContract", "parameter": {"value": {
        "owner_address": OWNER, "to_address": RECIPIENT, "amount": amount,
    }}}


def trigger(data, contract=TOKEN):
    return {"type": "TriggerSmartContract", "parameter": {"value": {
        "owner_address": OWNER, "contract_address": contract, "data": data,
    }}}


def call(selector, amount):
    return f"{selector}{RECIPIENT[2:]:0>64}{amount:064x}"


def transaction(*contracts, tx_id="test-tx", status="SUCCESS"):
    return {"txID": tx_id, "ret": [{"contractRet": status}], "raw_data": {"contract": list(contracts)}}


class BlockTransferTests(SimpleTestCase):
    def test_transfer_contracts_keep_original_indices_and_exact_smallest_units(self):
        block = {"transactions": [transaction(
            native("27"),
            trigger(call("a9059cbb", MAX_STORED), contract="41" + "03" * 20),
            trigger(call("A9059CBB", MAX_STORED)),
            trigger(call("a9059cbb", MAX_STORED + 1)),
            native(MAX_STORED + 1),
            native(1.5),
            native(True),
            native(-1),
        )]}

        events = parse_block_transfers(block, 7, usdt_contract=hex_to_address(TOKEN))

        self.assertEqual([(event["event_index"], event["currency"], event["amount_sun"]) for event in events], [
            (0, "TRX", 27), (2, "USDT", MAX_STORED),
        ])
        self.assertEqual(events[1]["block_number"], 7)
        self.assertEqual(events[1]["from_address"], hex_to_address(OWNER))
        self.assertEqual(events[1]["to_address"], hex_to_address(RECIPIENT))

    def test_malformed_calls_and_transactions_do_not_hide_later_valid_contracts(self):
        max_uint256 = (1 << 256) - 1
        valid_approval = call("095ea7b3", max_uint256)
        block = {"transactions": [
            transaction(native(8), tx_id=""),
            transaction(native(9), tx_id="a" * 129),
            transaction(native(10), tx_id="failed-tx", status="REVERT"),
            {**transaction(native(11)), "ret": [None]},
            transaction(
                trigger("a9059cbb" + "zz" * 64),
                trigger("095ea7b3" + "zz" * 64),
                {"type": "TransferContract", "parameter": None},
                {"type": "AccountPermissionUpdateContract", "parameter": {"value": {
                    "owner_address": OWNER, "owner": {"keys": True},
                }}},
                trigger(valid_approval),
                native(12),
            ),
        ]}

        events = parse_block_transfers(block, 8, usdt_contract=hex_to_address(TOKEN))
        alerts = parse_block_alerts(block, 8)

        self.assertEqual([(event["event_index"], event["amount_sun"]) for event in events], [(5, 12)])
        self.assertEqual([(alert["event_index"], alert["current_value"]["amount_raw"]) for alert in alerts], [
            (4, str(max_uint256)),
        ])
