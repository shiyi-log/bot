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


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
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
        for request, limit in zip(requests[3:], ("20", "200"), strict=True):
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params["limit"], [limit])
            self.assertEqual(params["only_confirmed"], ["true"])
            self.assertEqual(params["order_by"], ["block_timestamp,desc"])
        self.assertEqual(parse_qs(urlsplit(requests[3].full_url).query)["contract_address"], [DEFAULT_USDT_CONTRACT])

        self.assertEqual(set(reply), {"text", "reply_markup", "entities"})
        text = reply["text"]
        self.assertTrue(text.startswith(
            "🔔账户查询 → [ TRON ]\n\n👤账户类型：合约账户\n\n"
            f"📪查询地址：\n{ADDRESS}\n\n⏰创建时间：2023-11-15 06:13:20\n\n"
            "⭐最后活跃：2023-11-15 06:14:20\n\n"
        ))
        self.assertIn("💵TRX 余额：1.000005 TRX\n\n💵TRX 质押：6 TRX\n\n💵USDT 余额：2.50 USDT", text)
        self.assertIn("⚡可用能量：70 / 100\n\n🌐质押带宽：89 / 99\n\n🌐免费带宽：200 / 200", text)
        self.assertIn("拥有者（Owner）权限\n\n权限名称：owner（阈值 2）", text)
        self.assertIn(f"📪签名地址（权重 2）：\n{ADDRESS}", text)
        self.assertIn(f"📪签名地址（权重 1）：\n{PEER}", text)
        self.assertIn("权限名称：secondary（阈值 1）", text)
        self.assertIn("USDT 支出笔数：1\n\n📥USDT 收入笔数：1\n\n🔄USDT 自转笔数：1", text)
        history = [line[20:] for line in text.splitlines() if line.startswith("2023-")]
        self.assertEqual(history, [
            "自转账 6.00 USDT", "转入 5.00 TRX", "转入 4.00 USDT", "转出 3.00 TRX", "转入 2.00 TRX",
        ])
        self.assertNotIn("+0800", text)
        self.assertNotIn("\n\n\n", text)
        self.assertEqual(reply["reply_markup"]["inline_keyboard"], [[
            {"text": "🔎链上查询详情", "url": f"https://tronscan.org/#/address/{ADDRESS}"},
            {"text": "🔎查询转账记录", "url": f"https://tronscan.org/#/address/{ADDRESS}/transfers"},
        ]])
        self.assertEqual(self.spans(reply, "code"), [ADDRESS, ADDRESS, PEER])
        self.assertEqual(self.spans(reply, "text_link"), [line.split(" ", 1)[1] for line in history])
        self.assertEqual(
            [entry["url"] for entry in reply["entities"] if entry["type"] == "text_link"],
            [f"https://tronscan.org/#/transaction/{n:064x}" for n in (6, 5, 4, 3, 2)],
        )

    @staticmethod
    def spans(reply, style):
        text = reply["text"].encode("utf-16-le")
        return [
            text[2 * entry["offset"]:2 * (entry["offset"] + entry["length"])].decode("utf-16-le")
            for entry in reply["entities"] if entry["type"] == style
        ]

    def card(self, account, *, resources=None, balances=None, tokens=None, native=None):
        details = TronAddressDetails(account, resources or {}, balances or {}, tokens or [], native or [])
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch.object(
            self.provider, "get_address_details", return_value=details,
        ):
            return build_address_lookup_reply(ADDRESS)

    def test_multi_role_card_includes_stake_delegated_out_and_excludes_resources_received(self):
        signer = {"threshold": 1, "keys": [{"address": ADDRESS_HEX, "weight": 1}]}
        account = {
            "owner_permission": {**signer, "permission_name": "owner"},
            "active_permission": [{**signer, "permission_name": "active"}, {
                "permission_name": "🔑\nsecond", "threshold": 1, "keys": [{"address": PEER_HEX, "weight": 1}],
            }],
            "frozenV2": [{}, {"amount": 3_000_000_000}, {"type": "TRON_POWER"}],
            "frozen": [{"frozen_balance": 1_000_000}],
            "account_resource": {
                "frozen_balance_for_energy": {"frozen_balance": 2_000_000},
                "delegated_frozen_balance_for_energy": 4_000_000,
                "delegated_frozenV2_balance_for_energy": 8_000_000,
                "acquired_delegated_frozenV2_balance_for_energy": 500_000_000,
            },
            "delegated_frozen_balance_for_bandwidth": 16_000_000,
            "delegated_frozenV2_balance_for_bandwidth": 32_000_000,
            "acquired_delegated_frozen_balance_for_bandwidth": 200_000_000,
            "unfrozenV2": [{"unfreeze_amount": 100_000_000}],
        }
        reply = self.card(
            account, resources={"EnergyLimit": 22200, "EnergyUsed": 10, "freeNetLimit": 10, "freeNetUsed": 11},
            balances={"balance": 1, "trc20": [{DEFAULT_USDT_CONTRACT: "1234500000"}]},
            native=[native_transfer(2, PEER, ADDRESS)],
        )
        text = reply["text"]
        self.assertIn("👤账户类型：多签账户", text)
        self.assertIn("💵TRX 余额：0.000001 TRX", text)
        self.assertIn("💵TRX 质押：3,063 TRX", text)
        self.assertIn("💵USDT 余额：1,234.50 USDT", text)
        self.assertIn("⚡可用能量：22,190 / 22,200", text)
        self.assertIn("🌐免费带宽：0 / 10", text)
        self.assertIn("权限名称：active（阈值 1）", text)
        self.assertIn("权限名称：🔑 second（阈值 1）", text)
        self.assertEqual(self.spans(reply, "code"), [ADDRESS, ADDRESS, ADDRESS, PEER])
        self.assertEqual(self.spans(reply, "text_link"), ["2.00 TRX"])
        self.assertNotIn("自转笔数", text)

    def test_default_owner_and_active_do_not_imply_multisig_and_bad_hash_has_no_link(self):
        signer = {"threshold": 1, "keys": [{"address": ADDRESS_HEX, "weight": 1}]}
        account = {"owner_permission": signer, "active_permission": [signer]}
        transfer = {**token_transfer(1, PEER, ADDRESS), "transaction_id": "invalid"}
        reply = self.card(account, tokens=[transfer])
        self.assertIn("账户类型：普通账户", reply["text"])
        self.assertIn("转入 1.00 USDT", reply["text"])
        self.assertFalse(self.spans(reply, "text_link"))
        account["active_permission"] = [{"threshold": 2, "keys": signer["keys"] + [{"address": PEER, "weight": 1}]}]
        self.assertIn("账户类型：多签账户", self.card(account)["text"])

    def test_long_active_lists_keep_complete_links_and_explain_omissions(self):
        role = {"permission_name": "🪙" * 128, "threshold": 1, "keys": [{"address": PEER, "weight": 1}] * 50}
        reply = self.card(
            {"owner_permission": role, "active_permission": [role] * 120},
            native=[native_transfer(i, PEER, ADDRESS) for i in range(1, 8)],
        )
        self.assertIn("已省略", reply["text"])
        self.assertLessEqual(len(reply["text"].encode("utf-16-le")) // 2, 4096)
        self.assertLessEqual(len(reply["entities"]), 100)
        self.assertEqual(self.spans(reply, "text_link"), [f"{i}.00 TRX" for i in range(7, 2, -1)])

    def test_busy_address_explains_history_window_and_filters_non_transfers(self):
        rows = [native_transfer(i, PEER, ADDRESS, result="FAILED") for i in range(198)]
        rows += [{**native_transfer(8, PEER, ADDRESS), "ret": []}, native_transfer(3, ADDRESS, PEER)]
        reply = self.card({}, native=rows, tokens=[token_transfer(1, PEER, ADDRESS)])
        self.assertIn("TRX 仅查最近 200 条链上操作", reply["text"])
        self.assertEqual(self.spans(reply, "text_link"), ["3.00 TRX", "1.00 USDT"])
        self.assertIn("💵USDT 余额：—", reply["text"])

    def test_wrong_account_and_malformed_values_trigger_retry_instead_of_misleading_balances(self):
        for account, resources, balances in (
            ({"address": PEER}, {}, {}),
            ({}, {"address": PEER_HEX}, {}),
            ({}, {}, {"address": PEER}),
            ({"owner_permission": {"threshold": True}}, {}, {}),
            ({"active_permission": [{"keys": [{"weight": 2.7}]}]}, {}, {}),
            ({"balance": -1}, {}, {}),
            ({"delegated_frozenV2_balance_for_bandwidth": -1}, {}, {}),
            ({"frozenV2": {"amount": 8_000_000}}, {}, {}),
            ({"frozenV2": [{"amount": 8_000_000}, True]}, {}, {}),
            ({"frozen": None}, {}, {}),
            ({"account_resource": [{"delegated_frozenV2_balance_for_energy": 7_000_000}]}, {}, {}),
            ({"account_resource": {"frozen_balance_for_energy": []}}, {}, {}),
            ({}, {}, {"trc20": [{DEFAULT_USDT_CONTRACT: "invalid"}]}),
            ({}, {}, {"trc20": [{DEFAULT_USDT_CONTRACT: 0}, {DEFAULT_USDT_CONTRACT: 2}]}),
        ):
            responses = [{"address": ADDRESS_HEX, **account}, resources, {"data": [balances]}, {"data": []}, {"data": []}]
            with (
                self.subTest(account=account, resources=resources, balances=balances),
                patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)),
                patch("botcore.tron.providers.urllib.request.urlopen", side_effect=[
                    BytesIO(json.dumps(payload).encode()) for payload in responses
                ]),
                self.assertRaises(ValueError),
            ):
                build_address_lookup_reply(ADDRESS)

    def test_absent_account_and_missing_configuration_return_user_facing_replies(self):
        with patch("botcore.tron.address_lookup.configure_tron_provider", return_value=(self.provider, None)), patch(
            "botcore.tron.providers.urllib.request.urlopen", return_value=BytesIO(b"{}"),
        ) as urlopen:
            reply = build_address_lookup_reply(ADDRESS)
        self.assertEqual(reply["text"], f"🔔账户查询 → [ TRON ]\n\n👤账户状态：尚未激活\n\n📪查询地址：\n{ADDRESS}")
        self.assertEqual(self.spans(reply, "code"), [ADDRESS])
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
