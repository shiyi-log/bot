from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_callback_text_before_rollback(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    if buttons.exclude(callback_text="").exists():
        raise IrreversibleError(
            "旧版不支持按钮回调文案。请先备份并清空全部自定义回调文案（含已停用按钮），再重试回退。"
        )


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0028_wallet_buttons_and_recharge_draft'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambotbutton',
            name='callback_text',
            field=models.TextField(blank=True, db_default='', default='', max_length=4096, verbose_name='回调文案'),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_callback_text_before_rollback),
    ]
