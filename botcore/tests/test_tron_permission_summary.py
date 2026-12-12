from django.test import SimpleTestCase

from botcore.bot.tron_permission_summary import permission_summary
from botcore.tron.address_lookup import telegram_text_length
from botcore.tron.addresses import hex_to_address
from botcore.tron.normalization import normalize_permission_state


def signer(number: int, weight: int = 1) -> dict:
    return {"address": f"41{number:040x}", "weight": weight}


class PermissionSummaryTests(SimpleTestCase):
    def test_missing_signers_in_either_snapshot_do_not_imply_removal_or_addition(self):
        complete = normalize_permission_state({"owner": {"threshold": 1, "keys": [signer(1)]}})
        for role in ({"threshold": 2}, {"threshold": 2, "keys": []}):
            partial = normalize_permission_state({"owner": role})
            for previous, current, threshold in ((complete, partial, "1 → 2"), (partial, complete, "2 → 1")):
                with self.subTest(role=role, threshold=threshold):
                    self.assertCountEqual(permission_summary(previous, current), [
                        ("所有者阈值", threshold), ("所有者", "签名信息不完整，无法比较签名人"),
                    ])

    def test_owner_changes_distinguish_address_weight_and_threshold(self):
        before = normalize_permission_state({"owner": {"threshold": 1, "keys": [signer(1), signer(2)]}})
        after = normalize_permission_state({"owner": {"threshold": 2, "keys": [signer(1, 2), signer(3)]}})
        self.assertCountEqual(permission_summary(before, after), [
            ("所有者阈值", "1 → 2"),
            ("所有者签名权重", f"{hex_to_address(signer(1)['address'])}（1 → 2）"),
            ("所有者移除签名", f"{hex_to_address(signer(2)['address'])}（权重 1）"),
            ("所有者新增签名", f"{hex_to_address(signer(3)['address'])}（权重 1）"),
        ])

    def test_active_id_and_operation_changes_do_not_expose_external_text(self):
        owner = {"threshold": 1}
        active = {"id": 2, "threshold": 1, "operations": "0a"}
        unchanged = {"id": 3, "threshold": 1}
        before = normalize_permission_state({"owner": owner, "witness": owner, "actives": [active, unchanged]})
        after = normalize_permission_state({"owner": owner, "actives": [
            unchanged, {**active, "operations": "0b", "permission_name": "未验证\n\x00<b>文本</b>"},
        ]})
        self.assertCountEqual(permission_summary(before, after), [
            ("活跃权限 #2", "操作范围已变更"),
            ("活跃权限 #2", "名称已变更"),
            ("见证人", "已移除"),
        ])

    def test_active_without_id_preserves_position_when_only_the_signer_changes(self):
        owner = {"threshold": 1}
        before = normalize_permission_state({"owner": owner, "actives": [
            {"id": 2, "threshold": 1, "keys": [signer(1)]},
        ]})
        after = normalize_permission_state({"owner": owner, "witness": owner, "actives": [
            {"threshold": 1, "keys": [signer(2)]},
        ]})
        self.assertCountEqual(permission_summary(before, after), [
            ("见证人", "新增，阈值 1"),
            ("活跃权限 #2新增签名", f"{hex_to_address(signer(2)['address'])}（权重 1）"),
            ("活跃权限 #2移除签名", f"{hex_to_address(signer(1)['address'])}（权重 1）"),
        ])

    def test_absent_or_unusable_previous_snapshot_does_not_invent_zero(self):
        current = {"owner_permission": {"threshold": 2}}
        for previous in ({}, None, {"owner_permission": {"threshold": False}}):
            with self.subTest(previous=previous):
                self.assertEqual(permission_summary(previous, current), [
                    ("上次权限", "暂无快照"), ("所有者阈值", "2"),
                ])
        self.assertEqual(permission_summary(current, current), [("权限对比", "与已保存快照一致")])

    def test_malformed_current_snapshot_is_not_rendered(self):
        for current in (
            None, {}, {"active_permissions": "bad"}, {"owner_permission": {"threshold": True}},
            {"owner_permission": {"threshold": 1, "keys": [None]}},
            {"owner_permission": {"threshold": 1, "keys": [{"address": "invalid", "weight": 1}]}},
            {"owner_permission": {"threshold": 1, "keys": [
                {"address": hex_to_address(signer(1)["address"]), "weight": False},
            ]}},
        ):
            with self.subTest(current=current):
                self.assertEqual(permission_summary({}, current), [])

    def test_long_permissions_are_bounded_and_point_to_details(self):
        current = normalize_permission_state({"owner": {"threshold": 1, "keys": [signer(i) for i in range(100)]}})
        fields = permission_summary({}, current)
        self.assertIn("查看交易详情", fields[-1][1])
        self.assertLessEqual(telegram_text_length("\n".join(f"{k}：{v}" for k, v in fields)), 1000)
