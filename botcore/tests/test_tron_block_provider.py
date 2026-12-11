import json
from io import BytesIO
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from botcore.models import TronBlockCursor
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.providers import TronGridProvider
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
