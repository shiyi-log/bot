"""由操作人单独运行，仅核对事先已知的专用测试 Bot 身份。"""

from contextlib import closing
import getpass
import http.client
import json
import re
import ssl
import sys
import warnings


MAX_RESPONSE_BYTES = 65_536
USERNAME = re.compile(r"[A-Za-z0-9_]{5,32}")


class TelegramHTTPError(Exception):
    def __init__(self, status: int):
        self.status = status

    def advice(self) -> str:
        if 300 <= self.status < 400:
            return "请求被重定向，已停止。请核对网络环境。"
        if self.status in (401, 403, 404):
            return "请求被拒绝。请核对所选测试机器人及凭证。"
        if self.status == 429:
            return "请求受限。请稍后手动重试。"
        return "Telegram 返回异常状态。请稍后手动核对。"


def get_identity(token: str) -> tuple[int, str]:
    # 直连固定主机，拒绝跳转，不经代理或项目启动配置，也不记录请求路径。
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    with closing(http.client.HTTPSConnection("api.telegram.org", timeout=10, context=context)) as connection:
        connection.request("GET", f"/bot{token}/getMe", headers={"Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise TelegramHTTPError(response.status)
            body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ValueError
    result = payload.get("result")
    if not isinstance(result, dict) or result.get("is_bot") is not True:
        raise ValueError
    bot_id = result.get("id")
    username = result.get("username")
    if type(bot_id) is not int or bot_id <= 0 or not isinstance(username, str) or not USERNAME.fullmatch(username):
        raise ValueError
    return bot_id, username


def main(args: list[str]) -> int:
    if args != ["--live-test-bot"]:
        print("默认不联网。仅由本人使用 --live-test-bot 核验专用测试机器人，禁止在命令行传入凭证。")
        return 2
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        print("请在可信的独立交互终端中执行。未联网。")
        return 2

    print("仅限已确认身份的专用测试机器人。将直连 Telegram 查询一次 getMe，不收发消息。")
    try:
        expected_name = input("测试机器人公开用户名（非 Token）> ").strip().removeprefix("@")
        expected_id = input("测试机器人已知数字 ID（非 Token）> ").strip()
        if not USERNAME.fullmatch(expected_name) or not re.fullmatch(r"[1-9][0-9]{0,18}", expected_id):
            print("公开用户名或数字 ID 格式错误。未联网。")
            return 2
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("专用测试机器人 Token（隐藏输入）> ")
    except (Exception, KeyboardInterrupt):
        print("输入中断或无法隐藏输入。未联网。")
        return 2
    if not re.fullmatch(rf"{expected_id}:[A-Za-z0-9_-]+", token):
        print("凭证格式错误或与预期数字 ID 不符。未联网。")
        return 2

    try:
        bot_id, username = get_identity(token)
    except TelegramHTTPError as error:
        print("身份核验失败。" + error.advice())
        return 1
    except TimeoutError:
        print("身份核验失败。请求超时，请检查网络后手动重试。")
        return 1
    except ssl.SSLError:
        print("身份核验失败。TLS 连接异常，请核对网络与证书信任设置。")
        return 1
    except OSError:
        print("身份核验失败。无法完成连接，请检查网络。")
        return 1
    except ValueError:
        print("身份核验失败。响应格式、大小或身份字段无效，请停止测试。")
        return 1
    except (Exception, KeyboardInterrupt):
        # HTTP 异常及响应正文可能含凭证，不能回显或自动重试。
        print("身份核验失败。请检查网络、凭证和 Telegram 响应状态。")
        return 1
    if bot_id != int(expected_id) or username.casefold() != expected_name.casefold():
        print("身份不符。请停止测试并核对所选机器人。")
        return 1
    print("Telegram getMe 核验通过，测试机器人用户名与数字 ID 均匹配。尚未验证应用启停或收发。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
