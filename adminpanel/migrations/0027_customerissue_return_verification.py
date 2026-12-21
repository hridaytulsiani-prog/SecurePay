from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("adminpanel", "0026_contactmessage_attachment"),
    ]

    operations = [
        migrations.AddField(
            model_name="customerissue",
            name="return_verified",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="customerissue",
            name="return_verdict",
            field=models.CharField(
                blank=True,
                choices=[("correct", "Correct item"), ("incorrect", "Incorrect item")],
                default="",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="customerissue",
            name="return_verified_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
