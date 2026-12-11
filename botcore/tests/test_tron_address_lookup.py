import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from botcore.tron.address_lookup import build_address_lookup_reply
from botcore.tron.addresses import hex_to_address
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronAddressDetails, TronConfigurationError, TronGridProvider

ADDRESS_HEX = "41" + "00" * 20
PEER_HEX = "41" + "00" * 19 + "01"
ADDRESS = hex_to_address(ADDRESS_HEX)
PEER = hex_to_address(PEER_HEX)
BASE_TIME = 1_700_000_000_000


def token_transfer(number, sender, receiver, *, contract=DEFAULT_USDT_CONTRACT, event_type="Transfer"):
    return {
        "token_info": {"address": contract, "decimals": 6},
        "type": event_type,
        "transaction_id": f"{number:064x}",
        "from": sender,
        "to": receiver,
        "value": str(number * 1_000_000),
        "block_timestamp": BASE_TIME + number * 1000,
    }


def native_transfer(number, sender, receiver, *, result="SUCCESS"):
    return {
        "txID": f"{number:064x}",
        "ret": [{"contractRet": result}],
        "block_timestamp": BASE_TIME + number * 1000,
        "raw_data": {"timestamp": BASE_TIME, "contract": [{
            "type": "TransferContract",
            "parameter": {"value": {"owner_address": sender, "to_address": receiver, "amount": number * 1_000_000}},
        }]},
    }


class TronAddressLookupTests(SimpleTestCase):
    def setUp(self):
        self.provider = TronGridProvider("https://example.test", "synthetic-key")

    def test_live_reply_reads_confirmed_history_and_formats_only_matching_transfers(self):
        account = {
            "address": ADDRESS,
            "type": "Contract",
            "balance": 1_000_005,
            "create_time": BASE_TIME,
            "latest_opration_time": BASE_TIME + 60_000,
            "frozenV2": [{"amount": 5_000_000}],
            "frozen": [{"frozen_balance": 1_000_000}],
            "owner_permission": {"permission_name": "owner", "threshold": 2, "keys": [{
                "address": ADDRESS_HEX, "weight": 2,
            }]},
            "active_permission": [
                {"permission_name": "main", "threshold": 1, "keys": [{"address": PEER, "weight": 1}]},
                {"permission_name": "secondary", "threshold": 1},
            ],
        }
        resources = {"EnergyLimit": 100, "EnergyUsed": 30, "NetLimit": 99, "NetUsed": 10, "freeNetLimit": 200}
        balances = {"data": [{"trc20": [{PEER: "9000000"}, {DEFAULT_USDT_CONTRACT: "2500000"}]}]}
        tokens = {"data": [
            token_transfer(12, PEER, ADDRESS, contract=PEER),
            token_transfer(11, ADDRESS, PEER, event_type="Approval"),
            token_transfer(10, PEER, PEER),
            token_transfer(6, ADDRESS, ADDRESS),
            token_transfer(4, PEER, ADDRESS),
            token_transfer(1, ADDRESS, PEER),
        ]}
        native = {"data": [
            native_transfer(9, ADDRESS_HEX, PEER_HEX, result="FAILED"),
            native_transfer(5, PEER_HEX, ADDRESS_HEX),
            native_transfer(3, ADDRESS, PEER),
            native_transfer(2, PEER_HEX, ADDRESS_HEX),
        ]}
        bodies = [BytesIO(json.dumps(payload).encode()) for payload in [account, resources, balances, tokens, native]]
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch(
            "botcore.tron.providers.urllib.request.urlopen", side_effect=bodies,
        ) as urlopen:
            reply = build_address_lookup_reply(ADDRESS)

        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual([urlsplit(request.full_url).path for request in requests], [
            "/wallet/getaccount",
            "/wallet/getaccountresource",
            f"/v1/accounts/{ADDRESS}",
            f"/v1/accounts/{ADDRESS}/transactions/trc20",
            f"/v1/accounts/{ADDRESS}/transactions",
        ])
        for request in requests[:2]:
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(json.loads(request.data), {"address": ADDRESS, "visible": True})
        for request in requests[3:]:
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params["limit"], ["20"])
            self.assertEqual(params["only_confirmed"], ["true"])
            self.assertEqual(params["order_by"], ["block_timestamp,desc"])
        self.assertEqual(parse_qs(urlsplit(requests[3].full_url).query)["contract_address"], [DEFAULT_USDT_CONTRACT])

        self.assertEqual(set(reply), {"text", "reply_markup"})
        text = reply["text"]
        self.assertIn("账户类型：合约账户", text)
        self.assertIn("TRX 余额：1.000005 TRX", text)
        self.assertIn("TRX 质押：6 TRX", text)
        self.assertIn("USDT 余额：2.5 USDT", text)
        self.assertIn("能量：30 / 100（可用 70）", text)
        self.assertIn("质押带宽：10 / 99", text)
        self.assertIn("免费带宽：0 / 200", text)
        self.assertIn("拥有者权限 (Owner) · owner（阈值 2）", text)
        self.assertIn(f"{ADDRESS}（权重 2）", text)
        self.assertIn(f"{PEER}（权重 1）", text)
        self.assertNotIn("secondary", text)
        self.assertIn("本次查得 USDT 转入 1 笔，转出 1 笔，自转账 1 笔", text)
        history = [line.split(" ", 3)[-1] for line in text.splitlines() if line[:2] in {"1.", "2.", "3.", "4.", "5."}]
        self.assertEqual([line.split(" ", 1)[-1] for line in history], [
            "自转账 6 USDT", "转入 5 TRX", "转入 4 USDT", "转出 3 TRX", "转入 2 TRX",
        ])
        links = reply["reply_markup"]["inline_keyboard"]
        self.assertTrue(links[0][0]["url"].endswith(f"/address/{ADDRESS}"))
        self.assertTrue(links[1][0]["url"].endswith(f"/transaction/{6:064x}"))

    def test_absent_account_and_missing_configuration_return_user_facing_replies(self):
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch(
            "botcore.tron.providers.urllib.request.urlopen", return_value=BytesIO(b"{}"),
        ) as urlopen:
            reply = build_address_lookup_reply(ADDRESS)
        self.assertIn("尚未激活", reply["text"])
        urlopen.assert_called_once()
        with patch(
            "botcore.tron.address_lookup.configure_tron_provider",
            side_effect=TronConfigurationError("sensitive configuration detail"),
        ) as configure:
            self.assertIn("暂不可用", build_address_lookup_reply(ADDRESS)["text"])
            self.assertIn("有效", build_address_lookup_reply(ADDRESS.lower())["text"])
        configure.assert_called_once()

    def test_permission_sections_keep_total_reply_within_telegram_limit(self):
        keys = [{"address": ADDRESS, "weight": 1}] * 180
        details = TronAddressDetails({
            "owner_permission": {"permission_name": "🔑" * 120, "threshold": 2, "keys": keys},
            "active_permission": [{"permission_name": "other", "threshold": 1, "keys": keys}],
        }, {}, {}, [], [])
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch.object(
            self.provider, "get_address_details", return_value=details,
        ):
            text = build_address_lookup_reply(ADDRESS)["text"]

        self.assertLessEqual(len(text.encode("utf-16-le")) // 2, 4096)
        self.assertEqual(text.count("个密钥未显示"), 2)
        self.assertIn("未查到确认转账。", text)

    @patch("botcore.tron.providers.monotonic", return_value=0)
    def test_timeout_budget_covers_retrying_api_keys(self, clock):
        provider = TronGridProvider("https://example.test", "synthetic-key,synthetic-other-key")

        def reject_key(request, timeout):
            clock.return_value += 31
            raise HTTPError(request.full_url, 401, "unauthorized", None, None)

        with (
            patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(provider, None)),
            patch("botcore.tron.providers.urllib.request.urlopen", side_effect=reject_key) as urlopen,
        ):
            with self.assertRaises(TimeoutError):
                build_address_lookup_reply(ADDRESS)
        urlopen.assert_called_once()

    def test_provider_errors_are_not_reported_as_inactive_accounts(self):
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch(
            "botcore.tron.providers.urllib.request.urlopen", return_value=BytesIO(b'{"Error":"temporary failure"}'),
        ):
            with self.assertRaises(ValueError):
                build_address_lookup_reply(ADDRESS)

    def test_wallet_rejects_malformed_permission_shapes_before_more_requests(self):
        for permissions in (
            {"active_permission": 1},
            {"owner_permission": {"keys": 1}},
            {"active_permission": [1]},
            {"witness_permission": {"keys": [1]}},
        ):
            body = BytesIO(json.dumps({"address": ADDRESS, **permissions}).encode())
            with self.subTest(permissions=permissions), patch(
                "botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None),
            ), patch("botcore.tron.providers.urllib.request.urlopen", return_value=body) as urlopen:
                with self.assertRaisesRegex(ValueError, "Invalid TRON address lookup .*permission"):
                    build_address_lookup_reply(ADDRESS)
                urlopen.assert_called_once()

    def test_resource_numeric_overflow_is_a_retryable_response_error(self):
        account = {
            "address": ADDRESS,
            "owner_permission": None,
            "active_permission": [{"keys": None}],
            "witness_permission": {},
        }
        responses = [BytesIO(json.dumps(account).encode()), BytesIO(b'{"EnergyLimit":1e999}')]
        responses.extend(BytesIO(b'{"data":[]}') for _ in range(3))
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch(
            "botcore.tron.providers.urllib.request.urlopen", side_effect=responses,
        ):
            with self.assertRaisesRegex(ValueError, "Invalid TRON address lookup numeric value"):
                build_address_lookup_reply(ADDRESS)
