from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("adminpanel", "0028_contactmessage_call_request"),
    ]

    operations = [
        migrations.AddField(
            model_name="contactmessage",
            name="preferred_time",
            field=models.TimeField(blank=True, null=True),
        ),
    ]
