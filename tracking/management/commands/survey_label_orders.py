import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

ORDER_LIKE = re.compile(r"order|shipment\s*(?:no|number|id)?|reference|consignment", re.I)


class Command(BaseCommand):
    help = (
        "Catalog how every sample shipment label names its order id: "
        "courier, AWB, extracted order id, barcodes and the ORDER-ish text lines."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--root",
            default="test_labels",
            help="Sample-label root. Default: test_labels",
        )

    def handle(self, *args, **options):
        from tracking.api.v1.label_validator import validate_label
        from tracking.api.v1.validate import PDFValidator

        root = Path(options["root"])
        if not root.is_dir():
            raise CommandError(f"Not a directory: {root}")

        pdfs = sorted(root.rglob("*.pdf"))
        if not pdfs:
            raise CommandError(f"No PDFs under {root}")
        validator = PDFValidator()
        validator.from_color = False

        for pdf in pdfs:
            try:
                result = validate_label(str(pdf))
            except Exception as exc:  # keep surveying the rest
                self.stdout.write(f"{pdf}: EXTRACTION FAILED ({exc})")
                continue
            delivery_partner = result.delivery_partner
            if not delivery_partner:
                try:
                    delivery_partner, _ = PDFValidator._detect_courier_from_color(
                        str(pdf)
                    )
                except Exception:
                    delivery_partner = None
            courier_partner, _ = PDFValidator.detect_courier_partner_from_color(
                str(pdf), result.raw_text
            )
            order_id = validator.get_order_id(
                delivery_partner or "",
                result.raw_text,
                list(result.barcodes or []),
                courier_partner or "",
            )
            lines = [
                line.strip()
                for line in (result.raw_text or "").splitlines()
                if line.strip() and ORDER_LIKE.search(line)
            ]
            self.stdout.write(
                f"{pdf}\n"
                f"  courier={delivery_partner} partner={courier_partner} "
                f"awb={result.awb} order_id={order_id}\n"
                f"  barcodes={list(result.barcodes or [])}"
            )
            for line in lines[:8]:
                self.stdout.write(f"    | {line}")
