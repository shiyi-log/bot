"""本地测试币申请入口，未明确传入 --send 时仅检查本地状态。"""

import json

from django.core.management.base import BaseCommand

from botcore.services.testnet_faucet import GROUP_CHOICES, request_tokens


class Command(BaseCommand):
    help = "检查指定个人账号，仅在 --send 时向 TRON 官方开发者群公开发送一条领币请求。"

    def add_arguments(self, parser):
        parser.allow_abbrev = False
        parser.add_argument("--account-id", type=int, required=True)
        parser.add_argument("--network", choices=("nile", "shasta"), required=True)
        parser.add_argument("--asset", choices=("trx", "usdt"), required=True)
        parser.add_argument("--address", required=True)
        parser.add_argument("--group", choices=GROUP_CHOICES, default="en", help="默认英文群，zh1 和 zh2 分别为中文 1、2 群。")
        parser.add_argument("--send", action="store_true")
        parser.add_argument("--cooldown-key", action="store_true", help="仅预检时返回账号冷却标识。")
        parser.add_argument("--expected-account-key", metavar="HEX", help="仅发送时核对预检返回的账号冷却标识。")

    def handle(self, *args, **options):
        report = request_tokens(
            account_id=options["account_id"], network=options["network"],
            asset=options["asset"], address=options["address"], send=options["send"], group=options["group"],
            cooldown_key=options["cooldown_key"], expected_account_key=options["expected_account_key"],
        )
        return json.dumps(report)
