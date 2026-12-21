from django.db import migrations, models


class Migration(migrations.Migration):
    # 旧版仍可按原顺序读写队列，新增索引不改变已有数据或约束。
    bot_online = True
    dependencies = [("botcore", "0054_bark_setup_draft_activation")]

    operations = [
        migrations.AddIndex(
            model_name="privatesupporttask",
            index=models.Index(fields=["status", "next_attempt_at"], name="support_relay_due_idx"),
        ),
    ]
