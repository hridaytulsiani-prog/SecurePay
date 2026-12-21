from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("adminpanel", "0027_customerissue_return_verification"),
    ]

    operations = [
        migrations.AddField(
            model_name="contactmessage",
            name="kind",
            field=models.CharField(
                choices=[("message", "Message"), ("call", "Call request")],
                db_index=True,
                default="message",
                max_length=20,
            ),
        ),
        migrations.AddField(model_name="contactmessage", name="phone", field=models.CharField(blank=True, max_length=20)),
        migrations.AddField(model_name="contactmessage", name="business_name", field=models.CharField(blank=True, max_length=160)),
        migrations.AddField(model_name="contactmessage", name="preferred_date", field=models.DateField(blank=True, null=True)),
        migrations.AddField(
            model_name="contactmessage",
            name="preferred_slot",
            field=models.CharField(
                blank=True,
                choices=[
                    ("morning", "Morning (10am - 1pm IST)"),
                    ("afternoon", "Afternoon (2pm - 5pm IST)"),
                    ("evening", "Evening (5pm - 8pm IST)"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="contactmessage",
            name="call_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("requested", "Requested"),
                    ("confirmed", "Confirmed"),
                    ("completed", "Completed"),
                    ("no_show", "No show"),
                    ("cancelled", "Cancelled"),
                ],
                db_index=True,
                max_length=20,
            ),
        ),
        migrations.AddField(model_name="contactmessage", name="call_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="contactmessage", name="meet_link", field=models.CharField(blank=True, max_length=300)),
    ]
