import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('private_notices', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='NoticePreference',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('owner_id', models.PositiveBigIntegerField()),
                ('rules', models.JSONField(default=dict)),
                ('revision', models.UUIDField(default=uuid.uuid4, editable=False)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.telegrambot')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'owner_id'), name='pn_preference_owner')],
            },
        ),
    ]
