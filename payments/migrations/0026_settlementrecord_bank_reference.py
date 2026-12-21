from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0025_merchant_split_refund_return_policy"),
    ]

    operations = [
        migrations.AddField(
            model_name="settlementrecord",
            name="bank_reference",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
    ]
