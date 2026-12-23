from io import StringIO
import json
import ssl
import unittest
from unittest.mock import patch
import warnings

from scripts import verify_test_bot


LIVE_ARGS = ["--live-test-bot"]
FAKE_TOKEN = "42:TEST_BOT_TOKEN_PLACEHOLDER"
BOT = {"id": 42, "is_bot": True, "username": "ExampleTestBot"}


class VerifyTestBotTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("unexpected network")))
        self.https = self.enterContext(patch("http.client.HTTPSConnection"))
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps({"ok": True, "result": BOT}).encode()
        self.public = self.enterContext(patch("builtins.input", side_effect=["@examplEtestbot", "42"]))
        self.hidden = self.enterContext(patch("getpass.getpass", return_value=FAKE_TOKEN))
        self.terminal = StringIO()
        self.terminal.isatty = lambda: True
        for stream in ("stdin", "stdout", "stderr"):
            self.enterContext(patch(f"sys.{stream}", self.terminal))

    def check_result(self, expected_exit, message, args=LIVE_ARGS):
        self.terminal.truncate(0)
        self.terminal.seek(0)
        self.assertEqual(verify_test_bot.main(args), expected_exit)
        output = self.terminal.getvalue()
        self.assertIn(message, output)
        for private in ("TEST_BOT_TOKEN_PLACEHOLDER", "UnknownBot", "api.telegram.org", "/bot42"):
            self.assertNotIn(private, output)

    def test_requires_explicit_flag_without_other_arguments(self):
        for args in ([], [FAKE_TOKEN], [*LIVE_ARGS, FAKE_TOKEN]):
            self.check_result(2, "默认不联网", args)
        self.public.assert_not_called()
        self.hidden.assert_not_called()
        self.https.assert_not_called()

    def test_rejects_redirected_streams(self):
        self.terminal.isatty = lambda: False
        self.check_result(2, "交互终端")
        self.public.assert_not_called()
        self.hidden.assert_not_called()
        self.https.assert_not_called()

    def test_requires_valid_preselected_identity_before_token(self):
        for name, bot_id in (("", "42"), ("bad/name", "42"), ("ValidBot", "0"), ("ValidBot", "4.")):
            self.public.side_effect = [name, bot_id]
            self.check_result(2, "格式错误")
        self.hidden.assert_not_called()
        self.https.assert_not_called()

    def test_fails_closed_if_hidden_input_cannot_be_guaranteed(self):
        def fallback(prompt):
            warnings.warn(FAKE_TOKEN, verify_test_bot.getpass.GetPassWarning)
            return FAKE_TOKEN

        self.hidden.side_effect = fallback
        self.check_result(2, "无法隐藏输入")
        self.https.assert_not_called()

    def test_rejects_wrong_bot_and_invalid_tokens_before_network(self):
        for token in ("", "43:TEST_BOT_TOKEN_PLACEHOLDER", FAKE_TOKEN + "?", FAKE_TOKEN + "/", FAKE_TOKEN + "\n"):
            self.public.side_effect = [BOT["username"], "42"]
            self.hidden.return_value = token
            self.check_result(2, "凭证格式错误")
        self.https.assert_not_called()

    def test_known_identity_uses_one_direct_tls_get_me(self):
        self.check_result(0, "核验通过")
        self.https.assert_called_once()
        self.assertEqual(self.https.call_args.args, ("api.telegram.org",))
        self.assertEqual(self.https.call_args.kwargs["timeout"], 10)
        context = self.https.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.connection.request.assert_called_once_with(
            "GET", f"/bot{FAKE_TOKEN}/getMe", headers={"Accept": "application/json"}
        )
        self.response.read.assert_called_once_with(65_537)
        self.connection.close.assert_called_once()

    def test_rejects_unexpected_identity_without_disclosing_it(self):
        for result in ({**BOT, "username": "UnknownBot"}, {**BOT, "id": 43}):
            self.public.side_effect = [BOT["username"], "42"]
            self.response.read.return_value = json.dumps({"ok": True, "result": result}).encode()
            self.check_result(1, "身份不符")

    def test_redirects_and_http_errors_do_not_follow_or_retry(self):
        for status, advice in (
            (301, "重定向"), (302, "重定向"), (307, "重定向"), (308, "重定向"),
            (401, "请求被拒绝"), (403, "请求被拒绝"), (404, "请求被拒绝"),
            (429, "请求受限"), (500, "异常状态"),
        ):
            self.public.side_effect = [BOT["username"], "42"]
            self.https.reset_mock()
            self.response.status = status
            self.check_result(1, advice)
            self.https.assert_called_once()
            self.connection.request.assert_called_once()
            self.response.read.assert_not_called()
            self.connection.close.assert_called_once()

    def test_connection_errors_are_redacted_and_not_retried(self):
        for error, advice in (
            (TimeoutError, "请求超时"), (ssl.SSLError, "TLS 连接异常"),
            (OSError, "无法完成连接"), (RuntimeError, "核验失败"),
        ):
            self.public.side_effect = [BOT["username"], "42"]
            self.https.reset_mock()
            self.connection.request.side_effect = error(f"https://api.telegram.org/bot{FAKE_TOKEN}/getMe")
            self.check_result(1, advice)
            self.https.assert_called_once()
            self.connection.request.assert_called_once()
            self.connection.close.assert_called_once()

    def test_invalid_and_oversized_payloads_do_not_pass(self):
        valid = self.response.read.return_value
        for body in (
            valid.ljust(65_537), b"[]", FAKE_TOKEN.encode(), b"\xff",
            json.dumps({"ok": 1, "result": BOT}).encode(),
            json.dumps({"ok": True, "result": None}).encode(),
            json.dumps({"ok": True, "result": {**BOT, "id": 42.0}}).encode(),
            json.dumps({"ok": True, "result": {**BOT, "is_bot": 1}}).encode(),
            json.dumps({"ok": True, "result": {**BOT, "username": FAKE_TOKEN}}).encode(),
        ):
            self.public.side_effect = [BOT["username"], "42"]
            self.response.read.return_value = body
            self.check_result(1, "响应格式、大小或身份字段无效")


if __name__ == "__main__":
    unittest.main()
