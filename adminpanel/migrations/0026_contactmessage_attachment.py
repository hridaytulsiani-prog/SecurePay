from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("adminpanel", "0025_customerissue_refund_decision"),
    ]

    operations = [
        migrations.AddField(
            model_name="contactmessage",
            name="attachment",
            field=models.FileField(blank=True, null=True, upload_to="contact_messages/"),
        ),
    ]
