"""使用合成密钥和模拟 HTTPS 连接验证 Bark 官方推送协议。"""

import json
import traceback
from http.client import IncompleteRead
from unittest.mock import patch

from django.test import SimpleTestCase

from botcore.services.bark import BarkError, parse_device_key, send_bark


KEY = "Example_Bark-Key2026"


class BarkTransportTests(SimpleTestCase):
    def setUp(self):
        self.https = self.enterContext(patch("botcore.services.bark.HTTPSConnection"))
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"code":200,"message":"success"}'

    def send(self, key=KEY):
        send_bark(
            device_key=key, title="🔔账户变化", body="变动能量：-20\n\n可用能量：0", group="个人监控",
        )

    def test_copy_link_keeps_only_device_key(self):
        for value in (
            KEY, f"  {KEY}\n", f"https://api.day.app/{KEY}", f"HTTPS://API.DAY.APP/{KEY}/",
            f"https://api.day.app/{KEY}/推送标题/推送内容?group=other&device_key=OtherKey",
            f"https://api.day.app/{KEY}?sound=alarm",
        ):
            self.assertEqual(parse_device_key(value), KEY)
        self.https.assert_not_called()

    def test_reject_malformed_keys_and_other_destinations_before_connecting(self):
        for value in (
            None, "", "short", "x" * 129, f"{KEY}字", f"{KEY} {KEY}", f"key={KEY}",
            f"http://api.day.app/{KEY}", f"https://api.day.app.example/{KEY}",
            f"https://api.day.app@localhost/{KEY}", f"https://user@api.day.app/{KEY}",
            f"https://api.day.app:8080/{KEY}", f"https://api.day.app//{KEY}",
            f"https://api.day.app/{KEY}%2Fother", f"https://api.day.app/{KEY}/a\nb",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as caught:
                    parse_device_key(value)
                self.assertNotIn(KEY, str(caught.exception))
                with self.assertRaises(BarkError) as caught:
                    self.send(value)
                self.assertEqual(caught.exception.code, "invalid_key")
                self.assertFalse(caught.exception.retryable)
        self.https.assert_not_called()

    def test_single_utf8_json_push_with_secret_only_in_body(self):
        self.assertIsNone(self.send())
        self.https.assert_called_once_with("api.day.app", timeout=5)
        self.connection.request.assert_called_once()
        request = self.connection.request.call_args
        self.assertEqual(request.args, ("POST", "/push"))
        self.assertEqual(request.kwargs["headers"], {"Content-Type": "application/json"})
        self.assertEqual(json.loads(request.kwargs["body"].decode("utf-8")), {
            "device_key": KEY, "title": "🔔账户变化",
            "body": "变动能量：-20\n\n可用能量：0", "group": "个人监控",
        })
        self.connection.close.assert_called_once()

    def test_http_errors_do_not_read_or_follow_remote_content(self):
        for status, code, retryable in (
            (302, "rejected", False), (307, "rejected", False), (400, "rejected", False),
            (408, "unavailable", True), (429, "rate_limited", True), (503, "unavailable", True),
        ):
            with self.subTest(status=status):
                self.connection.reset_mock()
                self.response.status = status
                with self.assertRaises(BarkError) as caught:
                    self.send()
                self.assertEqual((caught.exception.code, caught.exception.retryable), (code, retryable))
                self.connection.request.assert_called_once()
                self.response.read.assert_not_called()
                self.connection.close.assert_called_once()

    def test_service_failure_and_malformed_reply_are_not_success(self):
        for code, retryable in ((400, False), (429, True), (500, True)):
            self.response.read.return_value = json.dumps({"code": code, "message": KEY}).encode()
            with self.assertRaises(BarkError) as caught:
                self.send()
            self.assertEqual(caught.exception.retryable, retryable)
            self.assertNotIn(KEY, str(caught.exception))
        for raw in (
            b"", b"[]", b"{}", b"\xff", b'{"code":"200"}', b'{"code":200.0}',
            b'{"code":200}' + b" " * 8192,
        ):
            self.response.read.return_value = raw
            with self.assertRaises(BarkError) as caught:
                self.send()
            self.assertEqual(caught.exception.code, "invalid_response")
            self.assertTrue(caught.exception.retryable)
            self.response.read.assert_called_with(8193)

    def test_network_errors_are_sanitized_and_connection_is_closed(self):
        for error in (TimeoutError(KEY), IncompleteRead(KEY.encode()), ConnectionError(KEY)):
            self.connection.reset_mock()
            self.response.read.side_effect = error
            try:
                self.send()
            except BarkError as exc:
                self.assertEqual(exc.code, "network_error")
                self.assertTrue(exc.retryable)
                self.assertNotIn(KEY, traceback.format_exc())
            else:
                self.fail("网络异常未上报")
            self.connection.close.assert_called_once()
        self.response.read.side_effect = None
        self.send()
