from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0026_settlementrecord_bank_reference"),
    ]

    operations = [
        migrations.CreateModel(
            name="ShopifyPixelHit",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("order_id", models.CharField(blank=True, default="", max_length=64)),
                ("order_name", models.CharField(blank=True, default="", max_length=64)),
                ("amount", models.CharField(blank=True, default="", max_length=32)),
                ("currency", models.CharField(blank=True, default="", max_length=10)),
                ("customer_ip", models.GenericIPAddressField(blank=True, null=True)),
                ("customer_user_agent", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
    ]
