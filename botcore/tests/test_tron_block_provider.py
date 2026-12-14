import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from botcore.models import TronBlockCursor
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.providers import TronGridProvider, solid_block_number
from botcore.tron.scanner import scan_blocks


def _block(number: int) -> dict:
    return {
        "blockID": f"{number:016x}" + "a" * 48,
        "block_header": {"raw_data": {"number": number, "timestamp": 1_700_000_000_000}},
    }


def _response(payload: object) -> BytesIO:
    return BytesIO(json.dumps(payload).encode())


def _provider() -> TronGridProvider:
    return TronGridProvider("https://example.test", "fake-tron-key")


class TronGridBlockProviderTests(SimpleTestCase):
    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_reads_block_height_from_compatible_responses(self, request):
        genesis = _block(0)
        del genesis["block_header"]["raw_data"]["number"]
        legacy = {"block_header": {"raw_data": {"number": "42"}}}
        last_scannable = (1 << 63) - 2
        request.side_effect = [
            _response(genesis), _response(legacy), _response(_block(42)), _response(_block(last_scannable)),
        ]

        provider = _provider()
        self.assertEqual(provider.get_latest_block_number(), 0)
        self.assertEqual(provider.get_latest_block_number(), 42)
        self.assertEqual(provider.get_block(42), _block(42))
        self.assertEqual(provider.get_latest_block_number(), last_scannable)

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_rejects_malformed_latest_height(self, request):
        for payload in (
            {},
            {"Error": "node unavailable"},
            {"block_header": {"raw_data": {"timestamp": 1}}},
            {"block_header": {"raw_data": {"number": True}}},
            {"block_header": {"raw_data": {"number": -1}}},
            {"block_header": {"raw_data": {"number": 42.5}}},
            _block((1 << 63) - 1),
            {"block_header": {"raw_data": {"number": "9999999999999999999"}}},
            {**_block(42), "blockID": "invalid"},
            {**_block(42), "blockID": _block(43)["blockID"]},
        ):
            with self.subTest(payload=payload):
                request.return_value = _response(payload)
                with self.assertRaises(ValueError):
                    _provider().get_latest_block_number()

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_rejects_wrong_block_and_malformed_transaction_lists(self, request):
        for payload in (
            {},
            {"Error": "unknown block"},
            _block(43),
            {**_block(42), "transactions": {}},
            {**_block(42), "transactions": [None]},
        ):
            with self.subTest(payload=payload):
                request.return_value = _response(payload)
                with self.assertRaises(ValueError):
                    _provider().get_block(42)


class SolidBlockProviderTests(SimpleTestCase):
    genesis = {"blockID": "00000000000000001ebf88508a03865c71d452e25f4d51194196a1d22b6653dc"}

    def setUp(self):
        self.provider = TronGridProvider("https://api.trongrid.io", "synthetic-key")
        self.open = self.enterContext(patch("botcore.tron.providers.urllib.request.urlopen"))
        self.clock = self.enterContext(patch("botcore.tron.providers.monotonic", return_value=100))
        self.tx = {
            "txID": "ab" * 32, "ret": [{"contractRet": "SUCCESS"}],
            "raw_data": {"contract": [{
                "type": "TransferContract", "parameter": {"value": {
                    "owner_address": "41" + "01" * 20, "to_address": "41" + "02" * 20, "amount": 10,
                }},
            }]},
        }

    def test_reads_solid_tip_then_explicit_block_with_shared_deadline(self):
        full = {**_block(42), "transactions": [self.tx]}
        self.open.side_effect = [_response(_block(43)), _response(full)]
        self.clock.side_effect = [100, 103]
        tip = self.provider.get_solid_block(None, deadline=110)
        self.assertEqual(solid_block_number(tip), 43)
        self.assertEqual(self.provider.get_solid_block(42, deadline=110), full)
        self.assertEqual([
            (call.args[0].full_url, json.loads(call.args[0].data), call.kwargs["timeout"])
            for call in self.open.call_args_list
        ], [
            ("https://api.trongrid.io/walletsolidity/getnowblock", {}, 10),
            ("https://api.trongrid.io/walletsolidity/getblockbynum", {"num": 42}, 7),
        ])

    def test_invalid_height_and_insecure_custom_endpoint_do_not_issue_requests(self):
        for number in (True, "42", -1, 1 << 63):
            with self.subTest(number=number), self.assertRaises(ValueError):
                self.provider.get_solid_block(number, deadline=110)
        with self.assertRaises(ValueError):
            TronGridProvider("http://example.test", "").get_solid_block(None, deadline=110)
        self.open.assert_not_called()

    def test_invalid_block_data_must_not_look_like_an_empty_block(self):
        truncated = _block(42)
        truncated["block_header"]["raw_data"]["txTrieRoot"] = "f" * 64
        for invalid in (
            {}, {"code": "SERVER_BUSY"}, _block(43), truncated, {**_block(42), "blockID": "bad"},
            {**_block(42), "blockID": _block(43)["blockID"]},
            *({"block_header": {"raw_data": {"number": 42, "timestamp": stamp}}}
              for stamp in (None, False, -1, 1_700_000_000, "invalid", 1 << 63)),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.open.return_value = _response(invalid)
                self.provider.get_solid_block(42, deadline=110)
        for transactions in (
            None, {}, [None], [self.tx["txID"]], [{"txID": self.tx["txID"]}],
            [self.tx, {**self.tx, "txID": self.tx["txID"].upper()}], [{**self.tx, "ret": []}],
            [{**self.tx, "raw_data": {"contract": [{"type": "TransferContract"}]}}],
        ):
            with self.subTest(transactions=transactions), self.assertRaises(ValueError):
                self.open.return_value = _response({**_block(42), "transactions": transactions})
                self.provider.get_solid_block(42, deadline=110)

    def test_genesis_failure_retries_and_only_success_is_shared_with_receipt_queries(self):
        custom = _provider()
        self.open.side_effect = [
            _response(_block(42)), _response({"blockID": "0" * 64}),
            _response(_block(42)), _response(self.genesis), _response({"id": self.tx["txID"]}),
            _response(_block(43)), _response(self.genesis),
        ]
        with self.assertRaises(ValueError):
            custom.get_solid_block(42, deadline=110)
        self.assertEqual(custom.get_solid_block(42, deadline=110), _block(42))
        receipt = custom.get_confirmed_transaction_receipt(self.tx["txID"], deadline=110)
        self.assertEqual(receipt["id"], self.tx["txID"])
        self.assertEqual(self.open.call_count, 5)
        self.assertEqual(_provider().get_solid_block(None, deadline=110), _block(43))
        self.assertEqual(self.open.call_count, 7)

    def test_concurrent_first_requests_only_check_genesis_once(self):
        custom = _provider()
        barrier = Barrier(2, timeout=2)

        def respond(request, timeout):
            if request.full_url.endswith("/getnowblock"):
                barrier.wait()
                return _response(_block(42))
            self.assertEqual(json.loads(request.data), {"num": 0})
            return _response(self.genesis)

        self.open.side_effect = respond
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(custom.get_solid_block, None, deadline=110) for _ in range(2)]
            self.assertEqual([call.result() for call in calls], [_block(42), _block(42)])
        self.assertEqual(self.open.call_count, 3)

    def test_genesis_query_cannot_exceed_shared_deadline(self):
        self.open.return_value = _response(_block(42))
        self.clock.side_effect = [100, 109, 110]
        with self.assertRaises(TimeoutError):
            _provider().get_solid_block(42, deadline=110)
        self.open.assert_called_once()


class TronGridBlockCursorTests(TestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        self.enterContext(patch("botcore.tron.scanner.get_tron_store", return_value=self.store))

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_out_of_range_tip_is_rejected_before_initializing_cursor(self, request):
        request.side_effect = [
            _response({"block_header": {"raw_data": {"number": "9999999999999999999"}}}),
            _response(_block(43)), _response(_block(43)),
        ]
        provider = _provider()

        with self.assertRaises(ValueError):
            scan_blocks(provider, confirmations=0)
        self.assertIsNone(self.store.get("cursor", "mainnet"))
        self.assertFalse(TronBlockCursor.objects.exists())

        result = scan_blocks(provider, confirmations=0)
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 44)
        self.assertFalse(TronBlockCursor.objects.exists())

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_wrong_block_does_not_advance_cursor_and_is_retried_in_order(self, request):
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {
            "next_block": 43, "last_scanned_block": 42,
        }))
        request.side_effect = [
            _response(_block(43)), _response(_block(44)),
            _response(_block(44)), _response(_block(43)), _response(_block(44)),
        ]
        provider = _provider()

        with self.assertRaises(ValueError):
            scan_blocks(provider, confirmations=0)

        cursor = self.store.get("cursor", "mainnet")
        self.assertEqual((cursor["last_scanned_block"], cursor["next_block"]), (42, 43))

        result = scan_blocks(provider, confirmations=0)
        self.assertEqual(result["scanned"], 2)
        cursor = self.store.get("cursor", "mainnet")
        self.assertEqual((cursor["last_scanned_block"], cursor["next_block"]), (44, 45))
        self.assertEqual([
            json.loads(call.args[0].data)["num"]
            for call in request.call_args_list
            if call.args[0].full_url.endswith("/wallet/getblockbynum")
        ], [43, 43, 44])
