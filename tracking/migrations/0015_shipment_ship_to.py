from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tracking", "0014_returnshipment")]

    operations = [
        migrations.AddField(
            model_name="shipment",
            name="ship_to_address",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="shipment",
            name="ship_to_pincode",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
    ]
