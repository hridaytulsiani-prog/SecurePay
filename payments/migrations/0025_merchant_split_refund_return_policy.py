from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0024_merchantinfo_refund_return_policy"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="merchantinfo",
            name="refund_return_policy",
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="return_policy",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="refund_policy",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="refund_details",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="merchantinfo",
            name="refund_methods",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
