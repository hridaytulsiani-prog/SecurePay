"""Recording helper: attach a return shipping label PDF to an order."""
import os
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone
from payments.models.orderinfo import OrderInfo
from tracking.models.pdf_validation import PdfValidationRecord
from tracking.models.return_shipment import ReturnShipment


def _find_order(merchant_order_id):
    return (
        OrderInfo.objects.select_related("merchant", "shipment_id")
        .filter(Q(merchant_order_id=merchant_order_id) | Q(pa_order_id=merchant_order_id))
        .order_by("-order_date")
        .first()
    )


class Command(BaseCommand):
    help = "Attach a return shipping label PDF to an order (recorded as approved)."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Merchant order id (e.g. ES-26337-RE4Y).")
        parser.add_argument("--pdf", default="", help="Path to the return label PDF (optional - omit to update AWB/courier only).")
        parser.add_argument("--awb", default="", help="Return AWB printed on the label.")
        parser.add_argument("--courier", default="", help="Courier for the return leg.")

    def handle(self, *args, **options):
        order = _find_order(options["order"])
        if order is None:
            raise CommandError(f"No order found with id {options['order']}")
        pdf_path = (options.get("pdf") or "").strip()
        file_name = ""
        if pdf_path:
            if not os.path.isfile(pdf_path):
                raise CommandError(f"PDF not found: {pdf_path}")
            if not pdf_path.lower().endswith(".pdf"):
                raise CommandError("Only PDF files are accepted.")
            file_name = os.path.basename(pdf_path)
            if PdfValidationRecord.objects.filter(merchant_id=order.merchant_id, file_name=file_name).exists():
                raise CommandError(f"PDF already uploaded: {file_name}")
        awb = (options.get("awb") or "").strip()
        courier = (options.get("courier") or "").strip()
        shipment = order.return_shipments.exclude(status=ReturnShipment.STATUS_CANCELLED).order_by("-created_at").first()
        if shipment is None:
            shipment = ReturnShipment(order=order)
        if awb:
            shipment.awb = awb
        if courier:
            shipment.courier = courier
        if shipment.status == ReturnShipment.STATUS_CREATED and awb:
            shipment.status = ReturnShipment.STATUS_IN_TRANSIT
        shipment.save()
        if file_name:
            shipment.add_history("LABEL_UPLOADED", f"Return label {file_name} attached (awb={shipment.awb or 'n/a'})")
            record = PdfValidationRecord.objects.create(
                merchant_id=order.merchant_id,
                file_name=file_name,
                status="approved",
                verdict="CHECKED",
                order_id=order.merchant_order_id,
                awb=awb,
                delivery_partner=courier,
                courier_partner=courier,
                label_type="return",
                details={"manual_upload": True, "source": "upload_return_label"},
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Return label attached to {order.merchant_order_id}: {file_name} "
                    f"(record {record.id}, awb={awb or 'n/a'}, courier={courier or 'n/a'})."
                )
            )
        else:
            shipment.add_history("DETAILS_UPDATED", f"Return AWB/courier updated (awb={shipment.awb or 'n/a'})")
            self.stdout.write(
                self.style.SUCCESS(
                    f"Return details updated for {order.merchant_order_id}: "
                    f"awb={shipment.awb or 'n/a'}, courier={shipment.courier or 'n/a'}."
                )
            )