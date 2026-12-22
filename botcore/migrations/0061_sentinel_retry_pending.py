from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


class Migration(migrations.Migration):
    # 旧设置保留空值，在线扩展不重写已保存的来源或版本。
    bot_online = True
    dependencies = [("botcore", "0060_network_controls")]

    operations = [
        migrations.AddField(
            model_name="tronfreezesettings",
            name="sentinel_retry_pending",
            field=models.TextField(null=True, editable=False),
        ),
    ]

    def unapply(self, project_state, schema_editor, collect_sql=False):
        # 单独保护逆迁移，正向仍是托管更新器可在线执行的单条加列操作。
        if not collect_sql:
            apps = self.mutate_state(project_state).apps
            model = apps.get_model("botcore", "TronFreezeSettings")
            alias = schema_editor.connection.alias
            if self.operations[0].allow_migrate_model(alias, model) and model.objects.using(alias).filter(
                sentinel_retry_pending__isnull=False,
            ).exists():
                raise IrreversibleError("仍有待同步的 Telegram 限流记录，请保留新结构，完成同步后再回退。")
        return super().unapply(project_state, schema_editor, collect_sql=collect_sql)
