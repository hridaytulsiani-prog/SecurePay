from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0032_merchant_button_text_color"),
    ]

    operations = [
        migrations.AddField(
            model_name="merchantinfo",
            name="button_subtext_color",
            field=models.CharField(blank=True, default="", max_length=7),
        ),
    ]
