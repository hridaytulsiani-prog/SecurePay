"""Usage: python check_evidence.py [file_name] — dumps origin evidence."""
import os
import sys

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "securepay.settings")
django.setup()

from tracking.models.pdf_validation import PdfValidationRecord  # noqa: E402

name = sys.argv[1] if len(sys.argv) > 1 else ""
qs = PdfValidationRecord.objects.filter(order_id="9167035350").order_by("-uploaded_at")
if name:
    qs = qs.filter(file_name=name)
for r in qs[:4]:
    check = (r.details or {}).get("return_origin_check") or {}
    print("=" * 70)
    print("file:", r.file_name, "| status:", r.status, "| verdict:", r.verdict)
    print("origin_block:", (check.get("origin_block") or "")[:200])
    print(
        "origin:",
        check.get("origin_pincodes"),
        "| customer:",
        check.get("customer_pincodes"),
        "| vendor:",
        check.get("vendor_pincodes"),
    )
    print("route:", check.get("route", check.get("skipped", "n/a")))
