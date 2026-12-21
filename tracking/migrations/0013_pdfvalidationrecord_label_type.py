from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tracking", "0012_backfill_demo_pdf_files"),
    ]

    operations = [
        migrations.AddField(
            model_name="pdfvalidationrecord",
            name="label_type",
            field=models.CharField(
                choices=[("normal", "Normal"), ("return", "Return")],
                default="normal",
                max_length=16,
                db_index=True,
            ),
        ),
    ]
