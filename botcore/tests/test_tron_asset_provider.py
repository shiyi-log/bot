import json
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from botcore.tron.addresses import hex_to_address
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronGridProvider

ADDRESS_HEX = "41" + "01" * 20
ADDRESS = hex_to_address(ADDRESS_HEX)
TX_ID = "ab" * 32
HEIGHT = 12345
LATEST = {"data": [{"txID": TX_ID, "blockNumber": HEIGHT}]}
ACCOUNT = {"address": ADDRESS_HEX, "balance": "123", "trc20": [{DEFAULT_USDT_CONTRACT: "456"}]}
RESOURCES = {
    "EnergyLimit": 1000, "EnergyUsed": 100,
    "NetLimit": 500, "NetUsed": 90, "freeNetLimit": 600, "freeNetUsed": 80,
}


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class TransactionAssetProviderTests(SimpleTestCase):
    def setUp(self):
        self.provider = TronGridProvider("https://example.test", "synthetic-key")
        self.open = self.enterContext(patch("botcore.tron.providers.urllib.request.urlopen"))
        self.clock = self.enterContext(patch("botcore.tron.providers.monotonic", return_value=100))

    def responses(self, *payloads):
        self.open.reset_mock()
        self.open.side_effect = [BytesIO(json.dumps(payload).encode()) for payload in payloads]

    def availability(self):
        return self.provider.get_transaction_availability(ADDRESS, TX_ID, HEIGHT, deadline=110)

    def test_receipt_uses_transaction_info_and_preserves_the_full_payload(self):
        receipt = {"id": TX_ID, "blockNumber": HEIGHT, "receipt": {"net_usage": 32}, "fee": 123}
        self.responses(receipt)
        self.assertEqual(self.provider.get_transaction_receipt(TX_ID, deadline=110), receipt)
        request = self.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.test/wallet/gettransactioninfobyid")
        self.assertEqual(json.loads(request.data), {"value": TX_ID})
        self.assertEqual(self.open.call_args.kwargs["timeout"], 10)
        for error in ([], {"code": "SERVER_BUSY"}, {"Error": "private"}):
            with self.subTest(error=error):
                self.responses(error)
                with self.assertRaises(ValueError):
                    self.provider.get_transaction_receipt(TX_ID, deadline=110)

    def test_current_assets_are_bracketed_by_two_matching_latest_transactions(self):
        self.clock.side_effect = [100, 101, 103, 107]
        after = {"data": [{"txID": TX_ID.upper(), "blockNumber": HEIGHT}]}
        self.responses(LATEST, {"data": [ACCOUNT]}, RESOURCES, after)
        self.assertEqual(self.availability(), {
            "TRX": 123, "USDT": 456, "energy_available": 900, "bandwidth_available": 930,
        })
        self.assertEqual([call.kwargs["timeout"] for call in self.open.call_args_list], [10, 9, 7, 3])
        requests = [call.args[0] for call in self.open.call_args_list]
        account_path = f"/v1/accounts/{ADDRESS}"
        self.assertEqual([urlsplit(request.full_url).path for request in requests], [
            f"{account_path}/transactions", account_path, "/wallet/getaccountresource", f"{account_path}/transactions",
        ])
        for request in (requests[0], requests[-1]):
            self.assertEqual(parse_qs(urlsplit(request.full_url).query), {
                "limit": ["1"], "order_by": ["block_timestamp,desc"],
            })
        self.assertEqual(json.loads(requests[2].data), {"address": ADDRESS, "visible": True})

    def test_unverified_transaction_or_address_never_triggers_a_lookup(self):
        for args in (
            ("bad", TX_ID, HEIGHT), (ADDRESS, "short", HEIGHT),
            (ADDRESS, TX_ID, True), (ADDRESS, TX_ID, -1),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.provider.get_transaction_availability(*args, deadline=110), {})
        self.open.assert_not_called()

    def test_balance_only_checks_latest_twice_without_requesting_resources(self):
        self.responses(LATEST, {"data": [ACCOUNT]}, LATEST)
        balances = self.provider.get_transaction_balances(ADDRESS, TX_ID, HEIGHT, deadline=110)
        self.assertEqual(balances, {"TRX": 123, "USDT": 456})
        path = f"/v1/accounts/{ADDRESS}"
        self.assertEqual([urlsplit(req.args[0].full_url).path for req in self.open.call_args_list], [
            f"{path}/transactions", path, f"{path}/transactions",
        ])
        for change in ({"txID": "cd" * 32}, {"blockNumber": HEIGHT + 1}):
            other = {"data": [{**LATEST["data"][0], **change}]}
            self.responses(other)
            self.assertEqual(self.provider.get_transaction_balances(ADDRESS, TX_ID, HEIGHT, deadline=110), {})
            self.open.assert_called_once()
            self.responses(LATEST, {"data": [ACCOUNT]}, other)
            self.assertEqual(self.provider.get_transaction_balances(ADDRESS, TX_ID, HEIGHT, deadline=110), {})

    def test_latest_transaction_must_match_before_and_after_collection(self):
        for other in (
            {"data": []}, {"data": [*LATEST["data"], *LATEST["data"]]},
            {"data": [{"txID": "cd" * 32, "blockNumber": HEIGHT}]},
            {"data": [{"txID": TX_ID, "blockNumber": HEIGHT + 1}]},
            {"data": [{"txID": TX_ID}]}, {"code": "SERVER_BUSY"},
        ):
            with self.subTest(other=other):
                self.responses(other)
                self.assertEqual(self.availability(), {})
                self.open.assert_called_once()
                self.responses(LATEST, {"data": [ACCOUNT]}, RESOURCES, other)
                self.assertEqual(self.availability(), {})

    def test_omits_missing_fields_and_preserves_explicit_zero_balances(self):
        self.responses(LATEST, {"data": [{"address": ADDRESS, "balance": 0}]}, {"EnergyLimit": 0}, LATEST)
        self.assertEqual(self.availability(), {"TRX": 0, "energy_available": 0})
        self.responses(LATEST, {"data": [{"address": ADDRESS, "trc20": [{DEFAULT_USDT_CONTRACT: 0}]}]}, {}, LATEST)
        self.assertEqual(self.availability(), {"USDT": 0})
        self.provider = TronGridProvider("https://example.test", "synthetic-key", DEFAULT_USDT_CONTRACT.lower())
        self.responses(LATEST, {"data": [ACCOUNT]}, {}, LATEST)
        self.assertEqual(self.availability(), {"TRX": 123})

    def test_bad_asset_responses_cannot_create_a_trusted_snapshot(self):
        for account in (
            {"data": []}, {"data": [ACCOUNT, ACCOUNT]}, {"data": [{"balance": 1}]},
            {"data": [{**ACCOUNT, "address": DEFAULT_USDT_CONTRACT}]},
            {"data": [{**ACCOUNT, "balance": False}]},
            {"data": [{**ACCOUNT, "trc20": ACCOUNT["trc20"] * 2}]},
            {"data": [{**ACCOUNT, "trc20": [{DEFAULT_USDT_CONTRACT: -1}]}]},
        ):
            with self.subTest(account=account):
                self.responses(LATEST, account, RESOURCES, LATEST)
                self.assertEqual(self.availability(), {})
        for resources in (
            {"code": "SERVER_BUSY"}, {"NetLimit": -1}, {"EnergyUsed": True},
            {**RESOURCES, "address": DEFAULT_USDT_CONTRACT},
        ):
            with self.subTest(resources=resources):
                self.responses(LATEST, {"data": [ACCOUNT]}, resources, LATEST)
                self.assertEqual(self.availability(), {})

    def test_deadline_reached_before_second_check_yields_no_unverified_result(self):
        self.responses(LATEST, {"data": [ACCOUNT]}, RESOURCES)
        self.clock.side_effect = [100, 101, 109, 110]
        with self.assertRaises(TimeoutError):
            self.availability()
        self.assertEqual(self.open.call_count, 3)
