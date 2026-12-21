from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0035_wixorderevent"),
    ]

    operations = [
        migrations.CreateModel(
            name="ShopifyStore",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("shop_domain", models.CharField(max_length=128, unique=True)),
                ("is_active", models.BooleanField(default=True)),
                ("prewarm_enabled", models.BooleanField(default=True)),
                ("prepaid_discount_percent", models.DecimalField(decimal_places=2, default=0, max_digits=5)),
                ("access_token", models.CharField(blank=True, default="", max_length=255)),
                ("installed_at", models.DateTimeField(blank=True, null=True)),
                ("uninstalled_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("merchant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="shopify_stores", to="payments.merchantinfo")),
            ],
        ),
    ]
