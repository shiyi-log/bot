"""汇合已分别应用的主分支通知按钮和多级菜单，不重复建表或更改现有按钮。"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0037_notification_switches"),
        ("botcore", "0039_notification_switches"),
    ]

    # 两条路径均修改过 module 的选项，固定合并后的模型状态，不受迁移执行顺序影响。
    operations = [
        migrations.SeparateDatabaseAndState(state_operations=[
            migrations.AlterField(
                model_name='telegrambotbutton',
                name='module',
                field=models.CharField(
                    blank=True, default="", max_length=16,
                    choices=[
                        ("menu", "自定义菜单"),
                        ("tron_monitor", "TRON 地址监控"),
                        ("notifications", "通知管理"),
                        ("usdt_price", "实时 U 价"),
                        ("user_id", "查询用户 ID"),
                        ("group_id", "查询群组 ID"),
                        ("channel_id", "查询频道 ID"),
                        ("profile", "个人中心"),
                        ("recharge", "充值"),
                        ("balance", "余额明细"),
                        ("orders", "我的订单"),
                        ("shop", "商城"),
                        ("welcome", "欢迎消息"),
                        ("clone", "机器人克隆"),
                    ],
                ),
            ),
        ]),
    ]
