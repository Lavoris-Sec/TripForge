from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("aibridge", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="airequest",
            name="claim_key",
            field=models.CharField(blank=True, editable=False, max_length=64),
        ),
    ]
