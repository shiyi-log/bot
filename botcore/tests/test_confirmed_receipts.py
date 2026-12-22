"""自动充值仅信主网已固化的转账，所有节点响应均由离线样本提供。"""

import json
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from botcore.tron.addresses import hex_to_address
from botcore.tron.confirmed_receipts import (
    ConfirmedReceipt, ConfirmedReceiptProvider, UnmatchedReceipt, verify_confirmed_receipt,
)
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronGridProvider
from botcore.tron.scanner import parse_block_transfers


TX_ID = "ab" * 32
HEIGHT = 12345
STAMP = 1760000000123
SENDER = "01" * 20
RECIPIENT = "02" * 20
USDT = "a614f803b6fd780986a42c78ec9c7f77e6ded13c"
TRANSFER = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
AMOUNT = 9007199254740993
GENESIS = "00000000000000001ebf88508a03865c71d452e25f4d51194196a1d22b6653dc"


def sample(usdt=False):
    info = {"id": TX_ID.upper(), "blockNumber": HEIGHT, "blockTimeStamp": STAMP, "receipt": {"net_usage": 256}}
    value = {"owner_address": "41" + SENDER}
    if usdt:
        value.update(contract_address="41" + USDT, data="a9059cbb" + RECIPIENT.zfill(64) + f"{AMOUNT:064x}")
        info.update(receipt={"result": "SUCCESS"}, contract_address="41" + USDT, log=[{
            "address": USDT, "topics": [TRANSFER, SENDER.zfill(64), RECIPIENT.zfill(64)], "data": f"{AMOUNT:064x}",
        }])
    else:
        value.update(to_address="41" + RECIPIENT, amount=AMOUNT)
    contract = {"type": "TriggerSmartContract" if usdt else "TransferContract", "parameter": {"value": value}}
    tx = {"txID": TX_ID, "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [contract]}}
    block = {"block_header": {"raw_data": {"timestamp": STAMP}}, "transactions": [tx]}
    event, = parse_block_transfers(block, HEIGHT)
    return event, info, tx


class ConfirmedReceiptTests(SimpleTestCase):
    def setUp(self):
        self.provider = Mock(spec=ConfirmedReceiptProvider)

    def verify(self, event, info, tx):
        self.provider.get_confirmed_transaction_receipt.return_value = info
        self.provider.get_confirmed_transaction.return_value = tx
        return verify_confirmed_receipt(self.provider, event, deadline=110)

    def test_solidified_trx_from_redis_with_omitted_success_and_no_tvm_result(self):
        event, info, tx = sample()
        event.update(tx_id=TX_ID.upper(), block_timestamp=event["block_timestamp"].isoformat())
        self.assertEqual(self.verify(event, info, tx), ConfirmedReceipt(
            TX_ID, 0, HEIGHT, datetime.fromtimestamp(STAMP / 1000, UTC), "TRX", "",
            hex_to_address(SENDER), hex_to_address(RECIPIENT), AMOUNT,
        ))
        self.provider.get_confirmed_transaction_receipt.assert_called_once_with(TX_ID, deadline=110)
        self.provider.get_confirmed_transaction.assert_called_once_with(TX_ID, deadline=110)

    def test_usdt_checks_log_in_addition_to_direct_transfer(self):
        event, info, tx = sample(usdt=True)
        info["log"].insert(0, {"address": SENDER, "topics": []})
        for status in ({}, {"result": "SUCESS"}, {"result": "SUCCESS"}):
            with self.subTest(status=status):
                self.assertEqual(self.verify(event, {**info, **status}, tx), ConfirmedReceipt(
                    TX_ID, 0, HEIGHT, datetime.fromtimestamp(STAMP / 1000, UTC), "USDT", DEFAULT_USDT_CONTRACT,
                    hex_to_address(SENDER), hex_to_address(RECIPIENT), AMOUNT,
                ))

    def test_invalid_events_are_not_looked_up(self):
        event, info, tx = sample()
        for patch_data in (
            {"tx_id": "bad"}, {"event_index": 1}, {"event_index": False}, {"amount_sun": 0},
            {"amount_sun": True}, {"amount_sun": 1 << 63}, {"currency": "TRC10"}, {"block_number": True},
            {"from_address": None}, {"to_address": "invalid"},
            {"from_address": event["to_address"]}, {"currency": "USDT", "contract_address": event["to_address"]},
        ):
            with self.subTest(patch_data=patch_data):
                self.assertIsNone(self.verify({**event, **patch_data}, info, tx))
        self.provider.get_confirmed_transaction_receipt.assert_not_called()

    def test_incomplete_or_unrelated_receipts_are_retryable_without_second_call(self):
        event, info, tx = sample(usdt=True)
        for response in (
            {}, None, {"id": TX_ID}, {**info, "id": "ff" * 32}, {**info, "blockNumber": True},
            {**info, "blockTimeStamp": str(STAMP)}, {**info, "blockTimeStamp": 10**50},
            {**info, "receipt": {}}, {**info, "receipt": None}, {**info, "result": False},
            {**info, "receipt": {"result": "DEFAULT"}}, {**info, "receipt": {"result": ["SUCCESS"]}},
        ):
            with self.subTest(response=response):
                self.assertIsNone(self.verify(event, response, tx))
        for stamp in ("malformed", "2026-01-01T08:00:00", None):
            self.assertIsNone(self.verify({**event, "block_timestamp": stamp}, info, tx))
        self.provider.get_confirmed_transaction.assert_not_called()
        self.assertIsNotNone(self.verify(event, info, tx))

    def test_moved_transaction_uses_solidified_time_and_height_after_reorg(self):
        event, info, tx = sample(usdt=True)
        result = self.verify(event, {**info, "blockNumber": HEIGHT + 1, "blockTimeStamp": STAMP + 3000}, tx)
        self.assertEqual(result.block_number, HEIGHT + 1)
        self.assertEqual(result.block_timestamp, datetime.fromtimestamp(STAMP / 1000 + 3, UTC))

    def test_solidified_failure_is_definitive(self):
        for usdt in (False, True):
            event, info, tx = sample(usdt)
            for changes in (
                {"result": "FAILED"}, {"receipt": {"result": "REVERT"}},
            ):
                with self.subTest(usdt=usdt, changes=changes), self.assertRaises(UnmatchedReceipt):
                    self.verify(event, {**info, **changes}, tx)
            for result in ({"contractRet": "OUT_OF_ENERGY"}, {"ret": "FAILED", "contractRet": "SUCCESS"}):
                with self.subTest(usdt=usdt, result=result), self.assertRaises(UnmatchedReceipt):
                    self.verify(event, info, {**tx, "ret": [result]})

    def test_transaction_body_and_result_must_prove_exactly_one_successful_call(self):
        for usdt in (False, True):
            event, info, tx = sample(usdt)
            for changes in (
                {"txID": "ff" * 32}, {"ret": []}, {"ret": [{}]}, {"raw_data": {}},
                {"raw_data": {"contract": tx["raw_data"]["contract"] * 2}}, {"ret": tx["ret"] * 2},
            ):
                with self.subTest(usdt=usdt, changes=changes):
                    self.assertIsNone(self.verify(event, info, {**tx, **changes}))
            value = tx["raw_data"]["contract"][0]["parameter"]["value"]
            for key in ("from_address", "to_address"):
                with self.subTest(key=key), self.assertRaises(UnmatchedReceipt):
                    self.verify({**event, key: hex_to_address("04" * 20)}, info, tx)
            if usdt:
                value["data"] = "a9059cbb" + RECIPIENT.zfill(64) + f"{AMOUNT + 1:064x}"
            else:
                value["amount"] += 1
            with self.assertRaises(UnmatchedReceipt):
                self.verify(event, info, tx)

    def test_usdt_does_not_credit_unrelated_or_malformed_logs(self):
        event, info, tx = sample(usdt=True)
        log = info["log"][0]
        topics = log["topics"]
        for logs in (
            None, [], [None], [{**log, "address": SENDER}], [{**log, "data": "1"}], [{**log, "data": "z" * 64}],
            [{**log, "topics": topics[:2]}], [{**log, "topics": ["00" * 32, *topics[1:]]}],
            [{**log, "topics": [TRANSFER, "01" * 12 + SENDER, topics[2]]}],
        ):
            with self.subTest(logs=logs):
                self.assertIsNone(self.verify(event, {**info, "log": logs}, tx))
        value = tx["raw_data"]["contract"][0]["parameter"]["value"]
        value["contract_address"] = "41" + SENDER
        self.assertIsNone(self.verify(event, info, tx))

    def test_usdt_rejects_conflicting_log_contract_amount_sender_recipient_and_duplicates(self):
        event, info, tx = sample(usdt=True)
        log = info["log"][0]
        for changes in (
            {"contract_address": "41" + SENDER}, {"log": [log, log]},
            {"log": [{**log, "data": f"{AMOUNT - 1:064x}"}]},
            {"log": [{**log, "topics": [TRANSFER, "0" * 64, RECIPIENT.zfill(64)]}]},
            {"log": [{**log, "topics": [TRANSFER, SENDER.zfill(64), "0" * 64]}]},
        ):
            with self.subTest(changes=changes), self.assertRaises(UnmatchedReceipt):
                self.verify(event, {**info, **changes}, tx)


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class ConfirmedProviderTests(SimpleTestCase):
    def setUp(self):
        self.provider = TronGridProvider("https://api.trongrid.io", "synthetic-key")
        self.open = self.enterContext(patch("botcore.tron.providers.urllib.request.urlopen"))
        self.clock = self.enterContext(patch("botcore.tron.providers.monotonic", return_value=100))

    def responses(self, *payloads):
        self.open.reset_mock()
        self.open.side_effect = [BytesIO(json.dumps(payload).encode()) for payload in payloads]

    def test_only_solidified_endpoints_share_one_request_deadline(self):
        event, info, tx = sample()
        self.responses(info, tx)
        self.clock.side_effect = [100, 103]
        self.assertIsNotNone(verify_confirmed_receipt(self.provider, event, deadline=110))
        calls = self.open.call_args_list
        self.assertEqual([call.kwargs["timeout"] for call in calls], [10, 7])
        self.assertEqual([call.args[0].full_url for call in calls], [
            "https://api.trongrid.io/walletsolidity/gettransactioninfobyid",
            "https://api.trongrid.io/walletsolidity/gettransactionbyid",
        ])
        self.assertEqual([json.loads(call.args[0].data) for call in calls], [{"value": TX_ID}] * 2)

    def test_custom_endpoint_must_prove_mainnet_genesis(self):
        event, info, tx = sample()
        insecure = TronGridProvider("http://example.test", "synthetic-key")
        with self.assertRaises(ValueError):
            verify_confirmed_receipt(insecure, event, deadline=110)
        self.open.assert_not_called()
        provider = TronGridProvider("https://example.test", "synthetic-key")
        for genesis in ({}, {"blockID": "00" * 32}, {"Error": "unavailable"}):
            self.responses(info, genesis)
            with self.subTest(genesis=genesis), self.assertRaises(ValueError):
                verify_confirmed_receipt(provider, event, deadline=110)
            self.assertEqual(self.open.call_count, 2)
        self.responses(info, {"blockID": GENESIS}, tx)
        self.assertIsNotNone(verify_confirmed_receipt(provider, event, deadline=110))
        request = self.open.call_args_list[1].args[0]
        self.assertEqual(request.full_url, "https://example.test/walletsolidity/getblockbynum")
        self.assertEqual(json.loads(request.data), {"num": 0})

    def test_missing_receipt_timeout_or_api_failure_does_not_fall_back(self):
        event, info, tx = sample()
        self.responses({})
        self.assertIsNone(verify_confirmed_receipt(self.provider, event, deadline=110))
        self.open.assert_called_once()
        self.responses(info, {"code": "SERVER_BUSY"})
        with self.assertRaises(ValueError):
            verify_confirmed_receipt(self.provider, event, deadline=110)
        self.responses(info)
        self.clock.side_effect = [100, 110]
        with self.assertRaises(TimeoutError):
            verify_confirmed_receipt(self.provider, event, deadline=110)
        self.open.assert_called_once()
        self.clock.side_effect = None
        self.responses(info, tx)
        self.assertIsNotNone(verify_confirmed_receipt(self.provider, event, deadline=110))
