"""待打包源只读接口、轮转、身份及有效期验证。"""

import json
from datetime import timedelta
from hashlib import sha256
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from botcore.tests.test_tron_usdt_freeze import CONFIRM, OTHER, STAMP, TARGET, TIME, submit, transaction, value
from botcore.tron.addresses import hex_to_address
from botcore.tron.freeze_pending import PendingProvider, poll_pending
from botcore.tron.providers import _MAINNET_GENESIS, TronRateLimited
from botcore.tron.usdt_freeze import MULTISIG_ADDRESS


GENESIS = {"blockID": _MAINNET_GENESIS}
MEMBER = {"result": {"result": True}, "constant_result": ["1".zfill(64)]}
NON_MEMBER = {"result": {"result": True}, "constant_result": ["0" * 64]}


def pending(data=None, *, seed=1):
    # 用合成字节固定摘要，不包含真实签名或节点返回的账户数据。
    encoded = bytes([seed]) * 32
    tx = transaction(value(submit() if data is None else data), tx_id=sha256(encoded).hexdigest())
    del tx["ret"]
    tx["signature"] = ["aa" * 64 + "00"]
    tx["raw_data_hex"] = encoded.hex()
    tx["raw_data"]["expiration"] = STAMP + 60_000
    return tx


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class PendingTests(SimpleTestCase):
    def setUp(self):
        self.provider = PendingProvider("https://fullnode.example.test")
        self.request = self.enterContext(patch.object(self.provider, "_request_json"))
        self.tx = pending()
        self.tx_id = self.tx["txID"]
        self.ids = {"txId": [self.tx_id]}

    def poll(self):
        return poll_pending(self.provider, now=TIME)

    def test_read_only_methods_membership_and_pending_replay(self):
        self.request.side_effect = [
            GENESIS, {"txId": [None, "bad", self.tx_id, self.tx_id.upper()]}, self.tx, MEMBER,
            self.ids, self.tx, MEMBER,
        ]
        expected = [{
            "alert_type": "usdt_freeze_pending", "address_value": hex_to_address(TARGET),
            "event_index": 0, "tx_id": self.tx_id, "observed_at": TIME, "expires_at": TIME + timedelta(minutes=1),
        }]
        self.assertEqual(self.poll(), expected)
        self.assertEqual(self.poll(), expected)
        calls = self.request.call_args_list
        self.assertEqual([item.args[0].split("/")[-1] for item in calls], [
            "getblockbynum", "gettransactionlistfrompending", "gettransactionfrompending", "triggerconstantcontract",
            "gettransactionlistfrompending", "gettransactionfrompending", "triggerconstantcontract",
        ])
        self.assertEqual(len({row.kwargs["deadline"] for row in calls[:4]}), 1)
        self.assertNotIn("data", calls[1].kwargs)
        self.assertEqual(json.loads(calls[2].kwargs["data"]), {"value": self.tx_id})
        self.assertEqual(json.loads(calls[3].kwargs["data"]), {
            "contract_address": MULTISIG_ADDRESS, "owner_address": hex_to_address(OTHER),
            "function_selector": "isOwner(address)", "visible": True, "parameter": OTHER[2:].zfill(64),
        })

    def test_wrong_network_and_invalid_pool_are_not_accepted(self):
        self.request.side_effect = [
            {"blockID": "0" * 64}, GENESIS, {}, {"txId": []}, {"Error": "failed"},
            {"txId": "bad"}, {"txId": [None, "bad"]},
        ]
        with self.assertRaises(ValueError):
            self.poll()
        for _ in range(2):
            self.assertEqual(self.poll(), [])
        for _ in range(3):
            with self.assertRaises(ValueError):
                self.poll()

    def test_stale_spoofed_or_invalid_transaction_does_not_query_membership(self):
        bad = [
            {}, {"txID": "f" * 64}, {"raw_data_hex": "ff"}, {"signature": []},
            {"signature": ["not-hex"]}, {"signature": ["00" * 65]}, {"signature": ["aa" * 65]},
            {"ret": [{"contractRet": "SUCCESS"}]}, {"blockNumber": 5},
            {"raw_data": None}, {"raw_data": {"contract": [None]}},
        ]
        raw = self.tx["raw_data"]
        bad.extend({"raw_data": {**raw, "expiration": expiry}} for expiry in (None, True, STAMP, STAMP + 86_400_001))
        for fields in ({"owner_address": "bad"}, {"call_value": 1}, {"call_token_value": 1}):
            tx = pending()
            tx["raw_data"]["contract"][0]["parameter"]["value"].update(fields)
            bad.append(tx)
        self.request.side_effect = [GENESIS, *(
            response for invalid in bad for response in (self.ids, {**self.tx, **invalid} if invalid else {})
        )]
        for _ in bad:
            self.assertEqual(self.poll(), [])
        self.assertEqual(self.request.call_count, 1 + 2 * len(bad))

    def test_multisig_caller_must_be_a_current_member(self):
        self.request.side_effect = [
            GENESIS, self.ids, self.tx, NON_MEMBER, self.ids, self.tx, {},
            self.ids, self.tx, {"result": {"result": False}, "constant_result": MEMBER["constant_result"]},
            self.ids, self.tx, MEMBER,
        ]
        self.assertEqual(self.poll(), [])
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.poll()
        self.assertEqual(len(self.poll()), 1)

    def test_ordinary_transactions_are_skipped_until_pool_eviction(self):
        unrelated = [
            pending(CONFIRM), pending(submit(amount=1), seed=2), pending(submit(OTHER), seed=3),
            pending(submit(selector="537df3b6"), seed=4), pending(seed=5),
        ]
        unrelated[-1]["raw_data"]["contract"][0]["parameter"]["value"]["contract_address"] = OTHER
        ids = {"txId": [tx["txID"] for tx in unrelated]}
        self.request.side_effect = [GENESIS, ids, *unrelated, ids, {}, self.ids, self.tx, MEMBER]
        self.assertFalse(self.poll())
        self.assertFalse(self.poll())
        self.assertFalse(self.poll())
        self.assertEqual(len(self.poll()), 1)

    def test_truncated_call_is_retried_next_round(self):
        self.request.side_effect = [GENESIS, self.ids, pending(submit()[:280]), self.ids, self.tx, MEMBER]
        with self.assertRaises(ValueError):
            self.poll()
        self.assertEqual(len(self.poll()), 1)

    def test_bounded_batch_rotates_after_misses_and_timeout(self):
        ids = {"txId": [f"{number:064x}" for number in range(12)] + [self.tx_id]}
        self.request.side_effect = [GENESIS, ids, *([{}] * 12), ids, self.tx, MEMBER, TimeoutError(), *([{}] * 10)]
        self.assertFalse(self.poll())
        self.assertEqual(self.request.call_count, 14)
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(json.loads(self.request.call_args_list[15].kwargs["data"]), {"value": self.tx_id})

    def test_budget_and_expiration_checked_before_reporting(self):
        self.request.side_effect = [GENESIS, self.ids, self.ids, self.tx, MEMBER]
        with patch("botcore.tron.freeze_pending.monotonic", side_effect=[0, 2]):
            self.assertFalse(self.poll())
        self.assertEqual(self.request.call_count, 2)
        with patch("botcore.tron.freeze_pending.timezone.now", side_effect=[TIME, TIME + timedelta(minutes=1)]):
            self.assertFalse(poll_pending(self.provider))

    def test_partial_timeout_keeps_polling_and_long_lifetime_is_capped(self):
        self.tx["raw_data"]["expiration"] = STAMP + 600_000
        self.request.side_effect = [
            GENESIS, {"txId": ["a" * 64, "b" * 64]}, {}, TimeoutError(), self.ids, self.tx, MEMBER,
        ]
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.poll()[0]["expires_at"], TIME + timedelta(seconds=60))

    def test_rate_limit_stops_batch_without_losing_a_prior_hit(self):
        ids = {"txId": [self.tx_id, "b" * 64, "c" * 64]}
        self.request.side_effect = [GENESIS, ids, self.tx, MEMBER, TronRateLimited(15), ids, TronRateLimited(15)]
        self.assertEqual(len(self.poll()), 1)
        with self.assertRaises(TronRateLimited):
            self.poll()
        self.assertEqual(self.request.call_count, 7)

    def test_public_keyless_node_request_does_not_use_project_credentials(self):
        provider = PendingProvider("https://fullnode.example.test")
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.headers = {}
        response.read.side_effect = [json.dumps(GENESIS).encode(), b"{}"]
        with patch("urllib.request.urlopen", return_value=response) as open_url:
            self.assertEqual(poll_pending(provider, now=TIME), [])
        for call in open_url.call_args_list:
            self.assertIsNone(call.args[0].get_header("Tron-pro-api-key"))
