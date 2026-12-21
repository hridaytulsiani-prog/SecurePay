from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("tracking", "0013_pdfvalidationrecord_label_type"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReturnShipment",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("awb", models.CharField(blank=True, default="", max_length=64)),
                ("courier", models.CharField(blank=True, default="", max_length=128)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("created", "Created"),
                            ("pickup_scheduled", "Pickup scheduled"),
                            ("in_transit", "In transit"),
                            ("delivered", "Delivered"),
                            ("cancelled", "Cancelled"),
                        ],
                        default="created",
                        max_length=32,
                    ),
                ),
                ("pickup_date", models.DateTimeField(blank=True, null=True)),
                ("delivered_at", models.DateTimeField(blank=True, null=True)),
                ("history", models.JSONField(blank=True, default=list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "order",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="return_shipments",
                        to="payments.orderinfo",
                    ),
                ),
            ],
        ),
    ]
