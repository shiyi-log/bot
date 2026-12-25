from django.db import migrations, models


class Migration(migrations.Migration):
    # 原有通知按隐私模式处理。旧版写入不需要提供内容，也不能发出新版本的预览。
    bot_online = True
    dependencies = [("botcore", "0055_add_support_relay_index")]

    operations = [
        migrations.AddField(
            model_name="barkpersonalnotice",
            name="private_preview",
            field=models.TextField(editable=False, null=True),
        ),
    ]
