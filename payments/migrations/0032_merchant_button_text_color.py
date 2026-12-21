from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0031_merchant_button_branding"),
    ]

    operations = [
        migrations.AddField(
            model_name="merchantinfo",
            name="button_text_color",
            field=models.CharField(blank=True, default="", max_length=7),
        ),
    ]
