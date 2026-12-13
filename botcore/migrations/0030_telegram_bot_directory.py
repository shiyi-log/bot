from itertools import islice

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


def seed_bot_directory(apps, schema_editor):
    db = schema_editor.connection.alias
    users = apps.get_model("botcore", "TelegramUser").objects.using(db)
    bot_users = apps.get_model("botcore", "TelegramBotUser").objects.using(db)
    members = apps.get_model("botcore", "TelegramGroupMember").objects.using(db)
    bot_group = apps.get_model("botcore", "TelegramBotGroup")

    # 只为已有关系保存当前公开资料。历史用户计数和首次私聊标志保持原值。
    profile = users.filter(pk=models.OuterRef("user_id")).order_by()
    bot_users.update(**{
        field: models.Subquery(profile.values(field))
        for field in ("username", "first_name", "last_name", "language_code")
    })

    # 历史群组只按可归属的发言记录回填，无法确定来源的匿名和服务消息保留在全局统计中。
    activity = members.order_by().values(
        "bot_id", "group_id", "group__title", "group__username", "group__group_type",
    ).annotate(
        total=models.Sum("message_count"),
        first_seen_at=models.Min("first_spoke_at"),
        last_seen_at=models.Max("last_spoke_at"),
    )
    rows = (
        bot_group(
            bot_id=row["bot_id"], group_id=row["group_id"], title=row["group__title"],
            username=row["group__username"], group_type=row["group__group_type"],
            message_count=row["total"], first_seen_at=row["first_seen_at"], last_seen_at=row["last_seen_at"],
        )
        for row in activity.iterator(chunk_size=500)
    )
    while batch := list(islice(rows, 500)):
        bot_group.objects.using(db).bulk_create(batch)


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0029_telegrambotbutton_callback_text'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambotuser',
            name='first_name',
            field=models.CharField(editable=False, max_length=128, null=True),
        ),
        migrations.AddField(
            model_name='telegrambotuser',
            name='language_code',
            field=models.CharField(editable=False, max_length=16, null=True),
        ),
        migrations.AddField(
            model_name='telegrambotuser',
            name='last_name',
            field=models.CharField(editable=False, max_length=128, null=True),
        ),
        migrations.AddField(
            model_name='telegrambotuser',
            name='username',
            field=models.CharField(editable=False, max_length=64, null=True),
        ),
        migrations.CreateModel(
            name='TelegramBotGroup',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(blank=True, max_length=255)),
                ('username', models.CharField(blank=True, max_length=64)),
                ('group_type', models.CharField(choices=[('group', 'Group'), ('supergroup', 'Supergroup'), ('channel', 'Channel')], max_length=16)),
                ('message_count', models.PositiveIntegerField(default=0)),
                ('first_seen_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('last_seen_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='groups', to='botcore.telegrambot')),
                ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='bots', to='botcore.telegramgroup')),
            ],
            options={
                'ordering': ['-last_seen_at'],
                'constraints': [models.UniqueConstraint(fields=('bot', 'group'), name='unique_telegram_bot_group')],
            },
        ),
        migrations.RunPython(seed_bot_directory, migrations.RunPython.noop),
    ]
