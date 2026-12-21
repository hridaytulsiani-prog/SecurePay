from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0033_merchant_button_subtext_color"),
    ]

    operations = [
        migrations.AddField(
            model_name="merchantinfo",
            name="button_width",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="button_logo",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
    ]
