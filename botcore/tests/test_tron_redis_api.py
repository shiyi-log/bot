from unittest.mock import Mock, patch

from django.test import override_settings
from rest_framework.test import APITestCase

from botcore.models import TronAddress, TronAlert, TronTransferEvent
from botcore.tron.redis_store import TronRedisUnavailable


EVENTS = "/api/tron/events/"
ALERTS = "/api/tron/alerts/"
STAMP = "2026-12-12T03:00:00+00:00"
ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
OTHER_ADDRESS = "TXLAQ63Xg1NAzckPwKHvzw7CSEmLMEqcdj"


def _event(record_id: int, height: int, currency: str = "USDT") -> dict:
    return {
        "id": record_id,
        "block_number": height,
        "block_timestamp": STAMP,
        "tx_id": f"synthetic-{record_id}",
        "event_index": 0,
        "currency": currency,
        "contract_address": "",
        "from_address": ADDRESS,
        "to_address": OTHER_ADDRESS,
        "amount_sun": 10_123_456,
        "created_at": STAMP,
    }


@override_settings(TRON_REDIS_URL="redis://example.test/0")
class TronRedisHistoryApiTests(APITestCase):
    def setUp(self):
        self.data = {"events": [], "alerts": []}
        self.store = Mock()
        self.store.records.side_effect = lambda collection: self.data[collection]
        self.store.get.side_effect = lambda collection, pk: next(
            (row for row in self.data[collection] if row["id"] == pk), None,
        )
        self.get_store = self.enterContext(
            patch("botcore.api.tron.views.get_tron_store", return_value=self.store),
        )

    def test_event_query_keeps_filters_search_order_paging_types_and_detail(self):
        self.data["events"] = [_event(1, 130), _event(2, 122), _event(3, 110, "TRX")]
        TronTransferEvent.objects.create(
            block_number=200, tx_id="legacy-only", currency="USDT",
            from_address=ADDRESS, to_address=OTHER_ADDRESS, amount_sun=100,
        )

        page = self.client.get(EVENTS, {
            "currency": "USDT", "search": f"synthetic {OTHER_ADDRESS}",
            "ordering": "block_number", "page_size": 1,
        })
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.data["count"], 2)
        self.assertIsNotNone(page.data["next"])
        self.assertEqual(page.data["results"][0]["id"], 2)
        self.assertEqual(page.data["results"][0]["amount_sun"], 10_123_456)
        self.assertEqual(page.data["results"][0]["block_timestamp"], "2026-12-12T11:00:00+08:00")

        match = self.client.get(EVENTS, {"block_number": 130})
        self.assertEqual([row["id"] for row in match.data["results"]], [1])
        self.assertEqual(self.client.get(f"{EVENTS}3/").data["currency"], "TRX")
        self.assertEqual(self.client.get(f"{EVENTS}3/?currency=USDT").status_code, 404)
        self.assertEqual(self.client.get(f"{EVENTS}987654/").status_code, 404)
        self.assertEqual(self.client.get(EVENTS, {"block_number": "invalid"}).status_code, 400)

    def test_alert_query_uses_current_label_and_keeps_old_address_after_replacement(self):
        address = TronAddress.objects.create(address=ADDRESS, label="当前监控标签")
        self.data["alerts"] = [{
            "id": 9,
            "address": address.pk,
            "address_value": ADDRESS,
            "address_label": "创建时标签",
            "alert_type": "resource_changed",
            "block_number": None,
            "block_timestamp": None,
            "tx_id": "",
            "event_index": 0,
            "previous_value": {"energy_available": 2},
            "current_value": {"energy_available": 4},
            "created_at": STAMP,
        }]

        response = self.client.get(ALERTS, {
            "address": address.pk, "alert_type": "resource_changed", "search": "当前监控",
        })
        self.assertEqual(response.status_code, 200)
        row, = response.data["results"]
        self.assertEqual(row["address"], address.pk)
        self.assertEqual(row["address_value"], ADDRESS)
        self.assertEqual(row["address_label"], "当前监控标签")
        self.assertIsNone(row["block_number"])
        self.assertIsNone(row["sampled_at"])
        self.assertIsNone(row["previous_sampled_at"])
        self.assertIsNone(row["sample_transaction"])
        self.assertEqual(row["current_value"], {"energy_available": 4})

        TronAddress.objects.filter(pk=address.pk).update(address=OTHER_ADDRESS, label="替换后")
        detail = self.client.get(f"{ALERTS}9/")
        self.assertEqual(detail.data["address_value"], ADDRESS)
        self.assertEqual(detail.data["address_label"], "创建时标签")
        self.assertEqual(self.client.get(ALERTS, {"search": "替换后"}).data["count"], 0)
        address.delete()
        self.assertEqual(self.client.get(f"{ALERTS}9/").status_code, 404)

    def test_resource_samples_keep_per_alert_labels_times_and_reference_transaction(self):
        address = TronAddress.objects.create(address=ADDRESS, label=" ", last_transaction_id="cd" * 32)
        source = {
            "address": address.pk, "address_value": ADDRESS, "alert_type": "resource_changed",
            "block_number": None, "block_timestamp": None, "tx_id": "", "event_index": 0,
            "previous_value": {"energy_available": 5}, "current_value": {"energy_available": 4},
            "created_at": STAMP,
        }
        tx_id = "Ab" * 32
        self.data["alerts"] = [
            {
                **source, "id": 7, "address_label": "原备注",
                "previous_sampled_at": "2026-12-12T02:58:00+00:00",
                "sampled_at": "2026-12-12T02:59:00+00:00",
                "sample_transaction": {
                    "tx_id": tx_id, "block_number": 100, "block_timestamp": "2026-12-12T02:45:00+00:00",
                    "extra": "不应返回",
                },
            },
            {**source, "id": 8, "address_label": "另一次备注"},
            {**source, "id": 9, "address_label": "", "sample_transaction": {"tx_id": "无效"}},
        ]
        response = self.client.get(ALERTS, {"search": f"原备注 {tx_id.lower()}"})
        self.assertEqual(response.status_code, 200)
        row, = response.data["results"]
        self.assertEqual(row["address_label"], "原备注")
        self.assertEqual(row["previous_sampled_at"], "2026-12-12T10:58:00+08:00")
        self.assertEqual(row["sampled_at"], "2026-12-12T10:59:00+08:00")
        self.assertEqual(row["sample_transaction"], {
            "tx_id": tx_id, "block_number": 100, "block_timestamp": "2026-12-12T10:45:00+08:00",
        })
        self.assertEqual((row["block_number"], row["block_timestamp"], row["tx_id"]), (None, None, ""))
        self.assertEqual(self.client.get(ALERTS, {"block_number": 100}).data["count"], 0)
        self.assertEqual(self.client.get(f"{ALERTS}7/").data, row)
        rows = self.client.get(ALERTS).data["results"]
        self.assertEqual([item["address_label"] for item in rows], ["", "另一次备注", "原备注"])
        self.assertIsNone(rows[0]["sample_transaction"])
        self.assertIsNone(rows[1]["sample_transaction"])
        address.refresh_from_db()
        self.assertEqual(address.label, " ")

    @override_settings(TRON_REDIS_URL="")
    def test_sql_archive_does_not_infer_resource_metadata_from_current_address(self):
        address = TronAddress.objects.create(address=ADDRESS, last_transaction_id="cd" * 32)
        TronAlert.objects.create(address=address, alert_type=TronAlert.Type.RESOURCE_CHANGED)
        row, = self.client.get(ALERTS).data["results"]
        for key in ("sampled_at", "previous_sampled_at", "sample_transaction"):
            self.assertIsNone(row[key])

    def test_trc10_alert_filter_preserves_raw_amount_and_direction(self):
        address = TronAddress.objects.create(address=ADDRESS)
        transfer = {
            "from_address": OTHER_ADDRESS, "to_address": ADDRESS,
            "token_id": "1000001", "amount_raw": "9007199254740993",
        }
        source = {
            "address": address.pk, "address_value": ADDRESS, "address_label": "",
            "block_number": 101, "block_timestamp": STAMP, "tx_id": "ab" * 32,
            "event_index": 0, "previous_value": {}, "created_at": STAMP,
        }
        self.data["alerts"] = [
            {**source, "id": 1, "alert_type": "trc10_transfer", "current_value": transfer},
            {**source, "id": 2, "alert_type": "permission_changed", "event_index": 1, "current_value": {}},
        ]
        response = self.client.get(ALERTS, {"alert_type": "trc10_transfer", "address": address.pk})
        self.assertEqual(response.status_code, 200)
        row, = response.data["results"]
        self.assertEqual(row["alert_type"], "trc10_transfer")
        self.assertEqual(row["current_value"], transfer)
        self.assertEqual(self.client.get(f"{ALERTS}2/", {"alert_type": "trc10_transfer"}).status_code, 404)
        self.assertEqual(self.client.post(ALERTS, {}, format="json").status_code, 405)

    def test_failed_redis_history_never_returns_sql_or_exposes_connection_value(self):
        self.get_store.side_effect = TronRedisUnavailable("redis://private-token@example.test")
        for path in (EVENTS, ALERTS, f"{ALERTS}9/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 503)
                self.assertNotIn(b"private-token", response.content)

    @patch("botcore.api.tron.views.check_address", side_effect=TronRedisUnavailable("private-token"))
    @patch("botcore.api.tron.views.configure_tron_provider", return_value=(None, None))
    def test_manual_address_check_returns_503_when_redis_commit_fails(self, configure_provider, check_address):
        address = TronAddress.objects.create(address=ADDRESS)

        response = self.client.post(f"/api/tron/addresses/{address.pk}/check/")

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"private-token", response.content)
