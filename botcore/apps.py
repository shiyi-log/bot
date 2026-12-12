from django.apps import AppConfig, apps as django_apps
from django.core.management.base import CommandError
from django.db import router, transaction
from django.db.models.signals import post_migrate


def create_backoffice_groups(sender, *, using, apps=django_apps, **kwargs):
    from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP, READ_ONLY_GROUP

    try:
        group = apps.get_model("auth", "Group")
    except LookupError:
        return
    if not router.allow_migrate_model(using, group):
        return

    groups = group.objects.using(using)
    with transaction.atomic(using=using):
        for name in (READ_ONLY_GROUP, OPERATOR_GROUP, COMMERCE_REVIEWER_GROUP):
            role, _ = groups.get_or_create(name=name)
            if role.name != name:
                raise CommandError(f"后台角色组 {name!r} 与已有组名冲突，请先核对已有组及其成员。")


class BotCoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "botcore"
    verbose_name = "Telegram TRON Bot"

    def ready(self):
        post_migrate.connect(create_backoffice_groups, sender=self, dispatch_uid="botcore.create_backoffice_groups")
