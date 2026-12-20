from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("botcore", "0053_bark_setup_drafts")]

    operations = [
        migrations.AddField(
            model_name="barksetupdraft",
            name="activated",
            field=models.BooleanField(default=False),
        ),
    ]
