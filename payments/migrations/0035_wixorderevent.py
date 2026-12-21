from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0034_merchant_button_layout"),
    ]

    operations = [
        migrations.CreateModel(
            name="WixOrderEvent",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("topic", models.CharField(blank=True, default="", max_length=64)),
                ("site", models.CharField(blank=True, default="", max_length=128)),
                ("customer_ip", models.GenericIPAddressField(blank=True, null=True)),
                ("payload", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
    ]
