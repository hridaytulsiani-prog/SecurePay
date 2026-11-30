import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIRequestFactory

from payments.models.customerinfo import CustomerInfo
from payments.models.merchantinfo import MerchantInfo
from payments.models.orderinfo import OrderInfo
from tracking.api.v1.validate import PDFValidator
from tracking.models.pdf_validation import PdfValidationRecord
from tracking.models.trackinginfo import Shipment


def _label_result(**overrides):
    fields = {
        "delivery_partner": "Ekart",
        "awb": "NEWWB",
        "barcodes": ["9167035350", "NEWWB"],
        "raw_text": "ORDER # : 9167035350",
        "is_authentic": True,
    }
    fields.update(overrides)
    raw_text = fields["raw_text"]
    barcodes = fields["barcodes"]
    return SimpleNamespace(
        delivery_partner=fields["delivery_partner"],
        awb=fields["awb"],
        barcodes=barcodes,
        raw_text=raw_text,
        is_authentic=fields["is_authentic"],
        to_dict=lambda: {"raw_text": raw_text, "barcodes": list(barcodes)},
    )


class PdfUpdateInPlaceTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="upd-key",
            merchant_salt="upd-salt",
            merchant_name="Update Merchant",
            merchant_email="update@example.com",
            merchant_phone="9999999991",
            password="secret",
            courier_preferences={"couriers": ["ekart"]},
        )
        self.customer = CustomerInfo.objects.create(
            customer_name="Update Customer",
            customer_email="update-customer@example.com",
            customer_phone="8888888881",
            customer_address="addr",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="9167035350",
            order_amount="100.00",
            order_status="paid",
            customer_info=self.customer,
        )
        self.record = PdfValidationRecord.objects.create(
            merchant=self.merchant,
            file_name="old.pdf",
            status="approved",
            verdict="EKART PASSED",
            order_id="9167035350",
            awb="OLDWB",
            delivery_partner="Ekart",
            courier_partner="Ekart",
            details={},
        )
        self.factory = APIRequestFactory()

    def _post_pdf(self, raw_text, **extra):
        view = PDFValidator.as_view()
        upload = SimpleUploadedFile("new.pdf", b"%PDF-1.4 fake", content_type="application/pdf")
        request = self.factory.post(
            "/tracking/pdf/upload",
            {"file": upload, **extra},
            format="multipart",
            HTTP_AUTHORIZATION="Bearer test-token",
        )
        patches = [
            patch(
                "tracking.api.v1.validate.get_merchant_id_from_token",
                return_value=self.merchant.id,
            ),
            patch(
                "tracking.api.v1.validate.validate_label",
                return_value=_label_result(raw_text=raw_text),
            ),
            patch.object(
                PDFValidator,
                "detect_courier_partner_from_color",
                return_value=("Ekart", False),
            ),
            patch.object(
                PDFValidator,
                "_merchant_courier_not_configured_response",
                return_value=None,
            ),
            patch.object(PDFValidator, "_process_pdf_record"),
        ]
        for entered in patches:
            entered.start()
        self.addCleanup(lambda: [entered.stop() for entered in patches])
        return view(request)

    def test_update_refreshes_same_row(self):
        response = self._post_pdf(
            "ORDER # : 9167035350",
            secureupi_order_id="9167035350",
            update_record_id=str(self.record.id),
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(
            PdfValidationRecord.objects.filter(merchant_id=self.merchant.id).count(), 1
        )
        row = PdfValidationRecord.objects.get(id=self.record.id)
        self.assertEqual(row.file_name, "new.pdf")
        self.assertEqual(row.status, "processing")
        self.assertEqual(row.order_id, "9167035350")
        self.assertEqual(row.awb, "NEWWB")

    def test_linked_order_reject_creates_no_row(self):
        from tracking.models.trackinginfo import Shipment

        shipment = Shipment.objects.create(awb="OLDWB", courier="Ekart")
        self.order.shipment_id = shipment
        self.order.save(update_fields=["shipment_id"])
        view = PDFValidator.as_view()
        upload = SimpleUploadedFile("another.pdf", b"%PDF-1.4 fake", content_type="application/pdf")
        request = self.factory.post(
            "/tracking/pdf/upload",
            {"file": upload},
            format="multipart",
            HTTP_AUTHORIZATION="Bearer test-token",
        )
        patches = [
            patch(
                "tracking.api.v1.validate.get_merchant_id_from_token",
                return_value=self.merchant.id,
            ),
            patch(
                "tracking.api.v1.validate.validate_label",
                return_value=_label_result(raw_text="ORDER # : 9167035350", awb="NEWBW2"),
            ),
            patch.object(
                PDFValidator,
                "detect_courier_partner_from_color",
                return_value=("Ekart", False),
            ),
            patch.object(
                PDFValidator,
                "_merchant_courier_not_configured_response",
                return_value=None,
            ),
            patch.object(PDFValidator, "_process_pdf_record"),
        ]
        for entered in patches:
            entered.start()
        self.addCleanup(lambda: [entered.stop() for entered in patches])
        response = view(request)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            PdfValidationRecord.objects.filter(merchant_id=self.merchant.id).count(), 1
        )

    def test_update_mismatch_leaves_row_untouched(self):
        response = self._post_pdf(
            "ORDER # : 0000000000",
            secureupi_order_id="9167035350",
            update_record_id=str(self.record.id),
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            PdfValidationRecord.objects.filter(merchant_id=self.merchant.id).count(), 1
        )
        row = PdfValidationRecord.objects.get(id=self.record.id)
        self.assertEqual(row.file_name, "old.pdf")
        self.assertEqual(row.status, "approved")
        self.assertEqual(row.awb, "OLDWB")


class PdfApproveDedupesSiblingsTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="dedupe-key",
            merchant_salt="dedupe-salt",
            merchant_name="Dedupe Merchant",
            merchant_email="dedupe@example.com",
            merchant_phone="9999999992",
            password="secret",
            courier_preferences={"couriers": ["ekart"]},
        )
        self.customer = CustomerInfo.objects.create(
            customer_name="Dedupe Customer",
            customer_email="dedupe-customer@example.com",
            customer_phone="8888888882",
            customer_address="addr",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="9167035350",
            order_amount="100.00",
            order_status="paid",
            customer_info=self.customer,
        )
        self.old_shipment = Shipment.objects.create(awb="OLDWB", courier="Ekart")
        self.order.shipment_id = self.old_shipment
        self.order.save(update_fields=["shipment_id"])
        self.record = PdfValidationRecord.objects.create(
            merchant=self.merchant,
            file_name="old.pdf",
            status="processing",
            verdict="CHECKING",
            order_id="9167035350",
            awb="OLDWB",
            delivery_partner="Ekart",
            courier_partner="Ekart",
            details={"processing": True},
        )
        self.sibling = PdfValidationRecord.objects.create(
            merchant=self.merchant,
            file_name="dup.pdf",
            status="not_approved",
            verdict="REJECTED",
            order_id="9167035350",
            awb="DUPWB",
            delivery_partner="Ekart",
            courier_partner="Ekart",
            details={},
        )
        self.dup_shipment = Shipment.objects.create(awb="DUPWB", courier="Ekart")
        self.other = PdfValidationRecord.objects.create(
            merchant=self.merchant,
            file_name="other.pdf",
            status="approved",
            verdict="EKART PASSED",
            order_id="OTHER1",
            awb="OTHERWB",
            delivery_partner="Ekart",
            courier_partner="Ekart",
            details={},
        )
        sample = (
            Path(__file__).resolve().parent.parent.parent
            / "test_labels"
            / "ekart"
            / "new"
            / "Ekart-Real.pdf"
        )
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
        handle.close()
        shutil.copyfile(sample, handle.name)
        self.temp_copy = handle.name

    def test_approve_links_replaces_and_dedupes(self):
        view = PDFValidator()
        with patch(
            "tracking.api.v1.validate.validate_label",
            return_value=_label_result(),
        ), patch(
            "tracking.api.v1.validate.analyze_shipping_label_pdf",
            return_value={"score": 5, "verdict": "likely_valid"},
        ), patch(
            "tracking.api.v1.validate.check_ekart_pdf",
            return_value={"verdict": "EKART PASSED", "score": 100, "failed_gate_count": 0},
        ), patch.object(
            PDFValidator, "_store_uploaded_pdf", return_value="stored/new.pdf"
        ):
            view._process_pdf_record(
                self.record.id, self.temp_copy, self.merchant.id, "9167035350", "OLDWB"
            )

        row = PdfValidationRecord.objects.get(id=self.record.id)
        self.assertEqual(row.status, "approved")
        self.assertEqual(row.awb, "NEWWB")
        self.order.refresh_from_db()
        self.assertEqual(self.order.shipment_id.awb, "NEWWB")
        self.assertFalse(Shipment.objects.filter(awb="OLDWB").exists())
        self.assertFalse(Shipment.objects.filter(awb="DUPWB").exists())
        self.assertFalse(
            PdfValidationRecord.objects.filter(id=self.sibling.id).exists()
        )
        self.assertTrue(PdfValidationRecord.objects.filter(id=self.other.id).exists())
        self.assertFalse(Path(self.temp_copy).exists())
