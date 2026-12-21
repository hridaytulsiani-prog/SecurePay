from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0028_shopifyorderevent"),
    ]

    operations = [
        migrations.AddField(
            model_name="shopifyorderevent",
            name="customer_ip",
            field=models.GenericIPAddressField(blank=True, null=True),
        ),
    ]
