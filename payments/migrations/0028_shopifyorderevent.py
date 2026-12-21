from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0027_shopifypixelhit"),
    ]

    operations = [
        migrations.CreateModel(
            name="ShopifyOrderEvent",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("topic", models.CharField(blank=True, default="", max_length=64)),
                ("shop_domain", models.CharField(blank=True, default="", max_length=128)),
                ("payload", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
    ]
