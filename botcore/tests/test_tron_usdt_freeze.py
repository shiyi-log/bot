from datetime import UTC, datetime

from django.test import SimpleTestCase

from botcore.tron.addresses import hex_to_address
from botcore.tron.usdt_freeze import freeze_candidates, receipt_alerts


WALLET = "410fa695d6b065707cb4e0ef73b751c93347682bf2"
USDT = "41a614f803b6fd780986a42c78ec9c7f77e6ded13c"
TARGET = "41" + "12" * 20
OTHER = "41" + "34" * 20
TX_ID = "ab" * 32
PROPOSAL = "f" * 64
CONFIRM = "c01a8c84" + PROPOSAL
EXECUTE = "ee22610b" + PROPOSAL
STAMP = 1_700_000_000_123
TIME = datetime.fromtimestamp(STAMP / 1000, UTC)
SUBMISSION = "c0ba8fe4b176c1714197d43b9cc6bcf797a4a7461c5fe8d0ef6e184ae7601e51"
EXECUTION = "33e13ecb54c3076d8e8bb8c2881800a4d972b792045ffae98fdf46df365fed75"
ADDED = "42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc"
CONFIRMATION = "4a504a94899432a9846e1aa406dceb1bcfd538bb839071d49d1e5e23f5be30ef"


def submit(destination=USDT[2:], target=TARGET, *, amount=0, offset=96, length=36, selector="0ecb93c0"):
    return (
        f"c6427474{destination:0>64}{amount:064x}{offset:064x}{length:064x}"
        f"{selector}{target:0>64}" + "00" * 28
    )


def value(data, wallet=WALLET):
    return {"contract_address": wallet, "data": data, "owner_address": OTHER}


def transaction(*calls, tx_id=TX_ID, status="SUCCESS"):
    return {
        "txID": tx_id,
        "ret": [{"contractRet": status}],
        "raw_data": {"contract": [
            {"type": "TriggerSmartContract", "parameter": {"value": call}} for call in calls
        ]},
    }


def log(issuer, topic, *words):
    return {"address": issuer, "topics": [topic, *words]}


def receipt(*logs):
    return {
        "id": TX_ID.upper(), "blockNumber": 7, "blockTimeStamp": STAMP, "contract_address": WALLET,
        "receipt": {"result": "SUCCESS"}, "log": list(logs),
    }


def alerts(data, info):
    return receipt_alerts(TX_ID, 3, value(data), info, 7, TIME)


SUBMITTED = log(WALLET[2:], SUBMISSION, PROPOSAL)
EXECUTED = log(WALLET[2:], EXECUTION, PROPOSAL)
FROZEN = log(USDT[2:], ADDED, TARGET[2:].zfill(64))
CONFIRMED = log(WALLET[2:], CONFIRMATION, OTHER[2:].zfill(64), PROPOSAL)


class FreezeCandidatesTests(SimpleTestCase):
    def test_successful_wallet_calls_keep_their_original_indices(self):
        calls = [
            value(submit(), OTHER), value(submit()), value(CONFIRM.upper(), WALLET[2:]),
            value(EXECUTE, hex_to_address(WALLET)),
        ]
        block = {"transactions": [
            transaction(value(submit()), status="REVERT"),
            transaction(value(CONFIRM), tx_id="bad"),
            {**transaction(value(EXECUTE)), "ret": [{"contractRet": "SUCCESS"}, {"contractRet": "REVERT"}]},
            transaction(*calls),
        ]}
        candidates = freeze_candidates(block)
        self.assertEqual([
            (tx_id, index, {key: item for key, item in candidate.items() if not key.startswith("_")})
            for tx_id, index, candidate in candidates
        ], [(TX_ID, i, calls[i]) for i in (1, 2, 3)])

    def test_only_exact_usdt_freeze_proposals_and_standard_calls_match(self):
        unsupported = [
            submit(OTHER), submit("42" + USDT[2:]), submit(target="42" + TARGET[2:]),
            submit(offset=64), submit(length=4), submit(amount=1), submit(selector="537df3b6"),
            submit()[:72], submit()[:136], submit()[:-2], submit(target="z" * 40),
            EXECUTE[:-1], "12345678" + PROPOSAL, "", None,
        ]
        calls = [value(data) for data in unsupported]
        calls.extend([
            value(submit() + "00"), value(submit()[:-1] + "1"),
            value(CONFIRM, OTHER), value(EXECUTE, USDT), value(submit(), "42" + WALLET[2:]),
        ])
        candidates = freeze_candidates({"transactions": [transaction(*calls)]})
        self.assertEqual([candidate[2]["data"] for candidate in candidates], [
            submit() + "00", submit()[:-1] + "1",
        ])


class FreezeReceiptTests(SimpleTestCase):
    def test_address_words_with_and_without_network_prefix_and_exact_uint256_proposal(self):
        for destination in (USDT[2:], USDT):
            for target in (TARGET[2:], TARGET):
                with self.subTest(destination=destination, target=target):
                    self.assertEqual(alerts(submit(destination, target).upper(), receipt(SUBMITTED, CONFIRMED)), [{
                        "alert_type": "usdt_freeze_proposed",
                        "address_value": hex_to_address(TARGET),
                        "block_number": 7, "block_timestamp": TIME, "tx_id": TX_ID, "event_index": 3,
                        "current_value": {
                            "contract_address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
                            "multisig_address": "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto",
                            "target_address": hex_to_address(TARGET),
                            "proposal_id": str(2**256 - 1), "submission_tx_id": TX_ID,
                        },
                    }])

    def test_confirmation_and_execution_need_both_contracts_freeze_evidence(self):
        for data in (CONFIRM, EXECUTE):
            with self.subTest(data=data):
                info = receipt(
                    CONFIRMED, log(hex_to_address(USDT), ADDED.upper(), TARGET.zfill(64)),
                    log(hex_to_address(WALLET), EXECUTION, PROPOSAL),
                )
                info["contract_address"] = hex_to_address(WALLET)
                info["result"] = "SUCESS"
                alert, = alerts(data, info)
                self.assertEqual(alert["alert_type"], "usdt_frozen")
                self.assertEqual(alert["address_value"], hex_to_address(TARGET))
                self.assertEqual(alert["current_value"]["proposal_id"], str(2**256 - 1))
                self.assertIsNone(alert["current_value"]["submission_tx_id"])

    def test_submission_with_immediate_execution_emits_only_the_freeze(self):
        info = receipt(SUBMITTED, CONFIRMED, FROZEN, EXECUTED)
        alert, = alerts(submit(), info)
        self.assertEqual(alert["alert_type"], "usdt_frozen")
        self.assertEqual(alert["current_value"]["submission_tx_id"], TX_ID)

    def test_multiple_submission_logs_match_the_candidate_contract_order(self):
        other_destination = OTHER[2:]
        first = submit(destination=other_destination)
        second = submit()
        tx = transaction(value(first), value(second))
        candidates = freeze_candidates({"transactions": [tx]})
        self.assertEqual(len(candidates), 1)
        tx_id, index, candidate = candidates[0]
        self.assertEqual((tx_id, index, candidate["_submission_ordinal"]), (TX_ID, 1, 1))
        info = receipt(
            log(WALLET, SUBMISSION, "0".zfill(64)),
            log(WALLET, SUBMISSION, PROPOSAL),
        )
        alert, = receipt_alerts(tx_id, index, candidate, info, 7, TIME)
        self.assertEqual(alert["current_value"]["proposal_id"], str(2**256 - 1))
        for logs in (info["log"][:1], info["log"][1:], [SUBMITTED, SUBMITTED]):
            with self.subTest(logs=logs), self.assertRaises(ValueError):
                receipt_alerts(tx_id, index, candidate, receipt(*logs), 7, TIME)

    def test_unrelated_proposal_execution_does_not_suppress_submission_warning(self):
        other_proposal = "1".zfill(64)
        info = receipt(SUBMITTED, FROZEN, log(WALLET, EXECUTION, other_proposal))
        alert, = alerts(submit(), info)
        self.assertEqual(alert["alert_type"], "usdt_freeze_proposed")
        self.assertEqual(alert["current_value"]["proposal_id"], str(2**256 - 1))

    def test_successful_outer_call_or_foreign_log_cannot_prove_a_freeze(self):
        for info in (
            receipt(CONFIRMED), receipt(CONFIRMED, log(WALLET, EXECUTION, "0" * 64)),
            receipt(log(OTHER, ADDED, TARGET.zfill(64))),
        ):
            self.assertEqual(alerts(CONFIRM, info), [])
        self.assertEqual(alerts(CONFIRM, receipt(CONFIRMED, EXECUTED)), [])
        empty = receipt()
        del empty["log"]
        self.assertEqual(alerts(EXECUTE, empty), [])
        with self.assertRaises(ValueError):
            receipt_alerts(
                TX_ID, 3, value(EXECUTE), empty, 7, TIME,
                expected_target=hex_to_address(TARGET),
            )

    def test_missing_failed_or_mismatched_receipts_require_retry(self):
        valid = receipt(CONFIRMED, FROZEN, EXECUTED)
        for invalid in (
            {"id": "ab" * 31}, {"id": "cd" * 32}, {"contract_address": OTHER},
            {"blockNumber": 8}, {"blockTimeStamp": STAMP + 1}, {"blockTimeStamp": float(STAMP)},
            {"result": "FAILED"}, {"log": [{"address": USDT}, EXECUTED]},
            {"receipt": None}, {"receipt": {}}, {"receipt": {"result": "REVERT"}},
            {"log": []}, {"log": None}, {"log": [None]}, {"log": [{"address": OTHER, "topics": [None]}]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                alerts(CONFIRM, {**valid, **invalid})
        for missing in ({}, None):
            with self.assertRaises(ValueError):
                alerts(CONFIRM, missing)

    def test_missing_ambiguous_or_contradictory_event_evidence_requires_retry(self):
        for data, info in (
            (submit(), receipt(CONFIRMED)),
            (submit(), receipt(SUBMITTED, CONFIRMED, EXECUTED)),
            (submit(), receipt(log(OTHER, SUBMISSION, PROPOSAL))),
            (submit(), receipt(SUBMITTED, SUBMITTED)),
            (submit(USDT, OTHER), receipt(SUBMITTED, FROZEN, EXECUTED)),
            (CONFIRM, receipt(FROZEN)),
            (CONFIRM, receipt(FROZEN, log(OTHER, EXECUTION, PROPOSAL))),
            (EXECUTE, receipt(FROZEN, FROZEN, EXECUTED)),
            (EXECUTE, receipt(log(USDT, ADDED, ("42" + TARGET[2:]).zfill(64)), EXECUTED)),
            (EXECUTE, receipt(log(USDT, ADDED, TARGET), EXECUTED)),
            (EXECUTE, receipt({**log(USDT, ADDED), "data": TARGET.zfill(64)}, EXECUTED)),
        ):
            with self.subTest(data=data, info=info), self.assertRaises(ValueError):
                alerts(data, info)
