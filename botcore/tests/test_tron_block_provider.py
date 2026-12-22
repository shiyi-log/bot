import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
from threading import Barrier
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from botcore.models import TronBlockCursor
from botcore.tests.test_tron_notification_events import native_transfer, usdt_transfer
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


def _full_block(number: int) -> dict:
    return {**_block(number), "transactions": [{**native_transfer(), "txID": f"{number:064x}"}]}


def _compressed(data: bytes) -> BytesIO:
    response = BytesIO(data)
    response.headers = {"Content-Encoding": "gzip"}
    return response


def _provider() -> TronGridProvider:
    return TronGridProvider("https://example.test", "fake-tron-key")


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class TronGridBlockProviderTests(SimpleTestCase):
    @patch("botcore.tron.providers._MAX_DECOMPRESSED_BLOCK_BYTES", 32)
    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_rejects_oversized_compressed_blocks(self, request):
        request.return_value = _compressed(gzip.compress(json.dumps(_full_block(42)).encode()))
        with self.assertRaisesMessage(ValueError, "解压后超过大小限制"):
            _provider().get_block(42)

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
            {**_block(42), "transactions": [{"txID": "ab" * 32}]},
        ):
            with self.subTest(payload=payload):
                request.return_value = _response(payload)
                with self.assertRaises(ValueError):
                    _provider().get_block(42)


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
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


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class TronGridBlockCursorTests(TestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        self.enterContext(patch("botcore.tron.scanner.get_tron_store", return_value=self.store))

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_full_tip_is_processed_once_and_excluded_from_parallel_requests(self, request):
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 40, "last_scanned_block": 39}))
        committed = []

        def respond(req, timeout):
            self.assertEqual(req.get_header("Accept-encoding"), "gzip")
            if req.full_url.endswith("/wallet/getnowblock"):
                return _compressed(gzip.compress(json.dumps(_full_block(43)).encode()))
            return _response(_block(json.loads(req.data)["num"]))

        request.side_effect = respond
        result = scan_blocks(
            _provider(), fetch_workers=4, batch_size=4,
            on_block_committed=lambda height, target: committed.append(height),
        )
        self.assertEqual(committed, [40, 41, 42, 43])
        self.assertEqual((result["scanned"], result["events"]), (4, 1))
        self.assertCountEqual([json.loads(c.args[0].data) for c in request.call_args_list], [
            {}, {"num": 40}, {"num": 41}, {"num": 42},
        ])

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_incomplete_tip_fetches_by_number_and_confirmations_never_use_newer_tip(self, request):
        incomplete = _full_block(43)
        del incomplete["block_header"]["raw_data"]["timestamp"]
        no_result = _full_block(43)
        no_result["transactions"][0]["ret"][0]["contractRet"] = ""
        no_type = _full_block(43)
        no_type["transactions"][0]["raw_data"]["contract"][0]["type"] = " "
        no_amount = _full_block(43)
        del no_amount["transactions"][0]["raw_data"]["contract"][0]["parameter"]["value"]["amount"]
        for tip, confirmations in (
            (_block(43), 0), (incomplete, 0), ({**_block(43), "transactions": []}, 0),
            (no_result, 0), (no_type, 0), (no_amount, 0),
            ({**_block(43), "transactions": [{"txID": "ab" * 32}]}, 0), (_full_block(44), 1),
        ):
            with self.subTest(tip=tip, confirmations=confirmations):
                request.reset_mock()
                request.side_effect = [_response(tip), _response(_full_block(43))]
                result = scan_blocks(_provider(), confirmations=confirmations, store=MemoryTronStore())
                self.assertEqual((result["last_scanned_block"], result["events"]), (43, 1))
                self.assertEqual([json.loads(c.args[0].data) for c in request.call_args_list], [{}, {"num": 43}])

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_partial_successful_transfer_refetches_and_damaged_block_keeps_cursor(self, request):
        for factory, key, broken in (
            (native_transfer, "amount", False),
            (native_transfer, "to_address", "41"),
            (native_transfer, "owner_address", " "),
            (usdt_transfer, "data", None),
            (usdt_transfer, "data", "a9059cbb00000000"),
            (usdt_transfer, "data", "095ea7b3"),
        ):
            with self.subTest(key=key, broken=broken):
                full = {**_block(43), "transactions": [{**factory(), "txID": "ab" * 32}]}
                partial = deepcopy(full)
                value = partial["transactions"][0]["raw_data"]["contract"][0]["parameter"]["value"]
                if broken is None:
                    del value[key]
                else:
                    value[key] = broken
                request.reset_mock()
                request.side_effect = [_response(partial), _response(full)]
                result = scan_blocks(_provider(), store=MemoryTronStore())
                self.assertEqual((result["last_scanned_block"], result["events"]), (43, 1))
                self.assertEqual([json.loads(c.args[0].data) for c in request.call_args_list], [{}, {"num": 43}])
                if broken is not None:
                    request.side_effect = [_response(partial), _response(partial)]
                    with self.assertRaises(ValueError):
                        scan_blocks(_provider())
                    self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 43)

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_empty_contract_call_confirmed_by_height_keeps_other_transfers(self, request):
        block = _full_block(43)
        other = usdt_transfer("41" + "f1" * 20)
        del other["raw_data"]["contract"][0]["parameter"]["value"]["data"]
        block["transactions"].append({**other, "txID": "ab" * 32})
        request.side_effect = [_response(block), _response(block)]
        result = scan_blocks(_provider())
        self.assertEqual((result["last_scanned_block"], result["events"]), (43, 1))
        self.assertEqual(request.call_count, 2)

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_bad_time_or_empty_parameters_in_both_responses_leave_block_pending(self, request):
        bad_time = _full_block(43)
        bad_time["block_header"]["raw_data"]["timestamp"] = 1_700_000_000
        empty = _full_block(43)
        empty["transactions"][0]["raw_data"]["contract"][0]["parameter"]["value"] = {}
        for payload in (bad_time, empty):
            with self.subTest(payload=payload):
                request.side_effect = [_response(payload), _response(payload)]
                with self.assertRaises(ValueError):
                    scan_blocks(_provider())
                self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 43)

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_parallel_backlog_boundary_and_jump_reuse_only_current_tip(self, request):
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 101, "last_scanned_block": 100}))
        tips = iter([150, 155])

        def respond(req, timeout):
            if req.full_url.endswith("/wallet/getnowblock"):
                return _response(_full_block(next(tips)))
            return _response(_block(json.loads(req.data)["num"]))

        request.side_effect = respond
        provider = _provider()
        first = scan_blocks(provider, fetch_workers=4, batch_size=4)
        self.assertNotIn("skipped", first)
        self.assertEqual((first["scanned"], first["last_scanned_block"], first["events"]), (4, 104, 0))
        self.assertCountEqual([json.loads(c.args[0].data) for c in request.call_args_list], [
            {}, {"num": 101}, {"num": 102}, {"num": 103}, {"num": 104},
        ])
        request.reset_mock()
        second = scan_blocks(provider, fetch_workers=4, batch_size=4)
        self.assertEqual((second["scanned"], second["last_scanned_block"], second["events"]), (1, 155, 1))
        self.assertEqual(second["skipped"], 50)
        self.assertEqual(self.store.get("cursor", "shop_solid")["next_block"], 155)
        request.assert_called_once()

    @patch("botcore.tron.providers.urllib.request.urlopen")
    def test_corrupt_gzip_never_advances_cursor(self, request):
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 43, "last_scanned_block": 42}))
        data = gzip.compress(json.dumps(_full_block(43)).encode())
        request.side_effect = [_compressed(data[:-4]), _response(_block(43)), _compressed(b"bad"), _compressed(data)]
        provider = _provider()
        for _ in range(2):
            with self.assertRaises(ValueError):
                scan_blocks(provider)
            self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 43)
        self.assertEqual(scan_blocks(provider)["events"], 1)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 44)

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
