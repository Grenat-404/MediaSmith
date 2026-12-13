from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("mediasmith", "0004_production_limits")]

    operations = [
        migrations.AddField(model_name="job", name="metrics", field=models.JSONField(blank=True, default=dict)),
    ]
