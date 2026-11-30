from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0023_paymentattempt_merchantproviderprofile"),
    ]

    operations = [
        migrations.AddField(
            model_name="merchantinfo",
            name="refund_return_policy",
            field=models.TextField(blank=True, default=""),
        ),
    ]
