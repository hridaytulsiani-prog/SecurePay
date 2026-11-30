from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Remove duplicate PDF validation rows: keep one row per merchant "
        "order (the approved one, else the latest), delete the rest with "
        "their orphaned shipments and stored files."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--merchant-id",
            type=int,
            default=None,
            help="Only clean one merchant. Default: all merchants.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Delete rows. Without it, only prints what would go.",
        )

    def handle(self, *args, **options):
        from tracking.api.v1.validate import PDFValidator
        from tracking.models.pdf_validation import PdfValidationRecord

        records = PdfValidationRecord.objects.all().order_by("id")
        if options["merchant_id"] is not None:
            records = records.filter(merchant_id=options["merchant_id"])

        groups = {}
        for record in records:
            if not record.order_id:
                continue
            groups.setdefault((record.merchant_id, record.order_id), []).append(record)

        removed = 0
        for (merchant_id, order_id), rows in sorted(groups.items(), key=lambda item: item[0]):
            if len(rows) < 2:
                continue
            approved = [row for row in rows if row.status == "approved"]
            if approved:
                keep = max(approved, key=lambda row: row.id)
            else:
                # No approved row: the oldest upload is the first real one.
                keep = min(rows, key=lambda row: row.id)
            for row in rows:
                if row.id == keep.id:
                    continue
                self.stdout.write(
                    f"merchant={merchant_id} order={order_id} "
                    f"remove id={row.id} file={row.file_name} status={row.status}"
                )
                if options["apply"]:
                    PDFValidator._discard_stored_pdf(row)
                    PDFValidator._delete_orphan_shipment((row.awb or "").strip())
                    row.delete()
                    removed += 1

        if options["apply"]:
            self.stdout.write(self.style.SUCCESS(f"Removed {removed} duplicate rows."))
        else:
            self.stdout.write("Dry run. Re-run with --apply to delete.")
