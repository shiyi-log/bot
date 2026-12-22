import json
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from botcore.tron.addresses import hex_to_address
from botcore.tron.providers import TronGridProvider

ADDRESS = hex_to_address("41" + "00" * 20)
BEFORE = 1_700_000_000_000


def _page(*timestamps, fingerprint=None):
    meta = {"links": {"next": "https://other.example.test/untrusted"}}
    if fingerprint is not None:
        meta["fingerprint"] = fingerprint
    return {"data": [{"block_timestamp": timestamp, "blockNumber": timestamp} for timestamp in timestamps], "meta": meta}


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class PriorTransactionsTests(SimpleTestCase):
    def setUp(self):
        self.provider = TronGridProvider("https://example.test", "synthetic-key")
        self.open = self.enterContext(patch("botcore.tron.providers.urllib.request.urlopen"))
        self.clock = self.enterContext(patch("botcore.tron.providers.monotonic", return_value=100))

    def history(self, *pages):
        self.open.side_effect = [BytesIO(json.dumps(page).encode()) for page in pages]
        return self.provider.iter_prior_transactions(ADDRESS, BEFORE, deadline=110)

    def test_reads_at_most_three_pages_using_only_the_fingerprint(self):
        history = self.history(
            _page(BEFORE - 1, BEFORE - 1, fingerprint="a+b/c="),
            _page(BEFORE - 2, fingerprint="second"),
            _page(BEFORE - 3),
        )
        self.open.assert_not_called()
        self.assertEqual(next(history)["block_timestamp"], BEFORE - 1)
        self.open.assert_called_once()
        self.clock.return_value = 106
        self.assertEqual([row["block_timestamp"] for row in history], [BEFORE - 1, BEFORE - 2, BEFORE - 3])
        self.assertEqual([call.kwargs["timeout"] for call in self.open.call_args_list], [10, 4, 4])
        for call, cursor in zip(self.open.call_args_list, [None, "a+b/c=", "second"], strict=True):
            url = urlsplit(call.args[0].full_url)
            self.assertEqual((url.scheme, url.netloc, url.path), (
                "https", "example.test", f"/v1/accounts/{ADDRESS}/transactions",
            ))
            params = {
                "only_from": ["true"], "order_by": ["block_timestamp,desc"],
                "limit": ["100"], "max_timestamp": [str(BEFORE - 1)],
            }
            if cursor:
                params["fingerprint"] = [cursor]
            self.assertEqual(parse_qs(url.query), params)

    def test_deadline_expiring_between_pages_skips_second_request(self):
        history = self.history(_page(BEFORE - 1, fingerprint="more"))
        next(history)
        self.clock.return_value = 110
        with self.assertRaises(TimeoutError):
            next(history)
        self.open.assert_called_once()

    def test_empty_page_or_missing_fingerprint_stops_iteration(self):
        for page in (_page(fingerprint="more"), _page(BEFORE - 1), {"data": []}):
            with self.subTest(page=page):
                self.open.reset_mock()
                self.assertEqual(list(self.history(page)), page["data"])
                self.open.assert_called_once()

    def test_rejects_bad_responses_before_yielding_any_row_on_that_page(self):
        for page in (
            {"code": "SERVER_BUSY"}, {"data": {}}, {"data": [{}]}, {"data": [None]},
            _page(BEFORE), _page(BEFORE - 2, BEFORE - 1), _page(True), _page(-1),
            _page(*([BEFORE - 1] * 101)), _page(BEFORE - 1, fingerprint=42),
        ):
            with self.subTest(page=page):
                self.open.reset_mock()
                with self.assertRaises(ValueError):
                    next(self.history(page))
                self.open.assert_called_once()

    def test_repeated_cursor_or_out_of_order_page_prevents_reading_older_transactions(self):
        for page in (_page(BEFORE - 3, fingerprint="same"), _page(BEFORE - 1, fingerprint="next")):
            with self.subTest(page=page):
                self.open.reset_mock()
                history = self.history(_page(BEFORE - 2, fingerprint="same"), page)
                next(history)
                with self.assertRaises(ValueError):
                    next(history)
                self.assertEqual(self.open.call_count, 2)

    def test_height_and_time_must_move_together_across_pages(self):
        for timestamp, height in [(1000, 999), (999, 1000), (999, 1001), (999, True)]:
            with self.subTest(timestamp=timestamp, height=height):
                page = _page(timestamp)
                page["data"][0]["blockNumber"] = height
                rows = self.history(_page(1000, fingerprint="more"), page)
                next(rows)
                with self.assertRaises(ValueError):
                    next(rows)
