from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("adminpanel", "0024_highvaluedecisionreview"),
    ]

    operations = [
        migrations.AlterField(
            model_name="customerissue",
            name="status",
            field=models.CharField(
                choices=[
                    ("new", "New"),
                    ("in_progress", "In progress"),
                    ("resolved", "Resolved"),
                    ("refund_approved", "Refund approved"),
                    ("refunded", "Refunded"),
                    ("refund_rejected", "Refund rejected"),
                ],
                default="new",
                max_length=20,
                db_index=True,
            ),
        ),
        migrations.AddField(
            model_name="customerissue",
            name="refund_decision",
            field=models.CharField(
                blank=True,
                choices=[("approved", "Approved"), ("rejected", "Rejected")],
                default="",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="customerissue",
            name="refund_amount",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name="customerissue",
            name="refund_method",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AddField(
            model_name="customerissue",
            name="refund_decided_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
