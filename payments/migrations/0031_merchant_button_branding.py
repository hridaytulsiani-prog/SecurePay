from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0030_storehippoorderevent"),
    ]

    operations = [
        migrations.AddField(
            model_name="merchantinfo",
            name="button_text",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="button_subtext",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="button_color",
            field=models.CharField(blank=True, default="", max_length=7),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="button_icon_url",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
    ]
