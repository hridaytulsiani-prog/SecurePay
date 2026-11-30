from django.test import SimpleTestCase

from tracking.api.v1.label_validator.identify import extract_awb
from tracking.api.v1.validate import PDFValidator, _is_order_mismatch


# Mirrors the real Ekart label from the bug report: the printed order line and
# the AWB line sit side by side, while the scannable barcode decodes to the
# tracking number rather than the merchant order id.
EKART_RAW_TEXT = """DELIVER TO: Bijaya Pujari MOBILE NO. : 7077335269
ORDER # : 9601937641
WEIGHT : 0.50 KG ROUTING CODE : NA
COURIER : Ekart Logistics Surface AWB # : SRTP2405552569
SKU16615784227600 Live Plants QTY 1 PRICE Rs.1,100.00
Invoice No. : Retail00125 Invoice Date : 2024-03-22 15:58:29"""


class EkartOrderIdExtractionTests(SimpleTestCase):
    def _validator(self):
        validator = PDFValidator()
        validator.from_color = False
        return validator

    def test_ekart_order_id_comes_from_order_line(self):
        order_id = self._validator().get_order_id(
            "Ekart Logistics Surface",
            EKART_RAW_TEXT,
            ["SRTP2405552569", "9601937641"],
            "Ekart",
        )
        self.assertEqual(order_id, "9601937641")

    def test_ekart_order_id_found_without_barcodes(self):
        order_id = self._validator().get_order_id(
            "Ekart Logistics Surface", EKART_RAW_TEXT, [], "Ekart"
        )
        self.assertEqual(order_id, "9601937641")


class StrictOrderTextTests(SimpleTestCase):
    def _validator(self):
        validator = PDFValidator()
        validator.from_color = False
        return validator

    def test_bare_order_hash_does_not_capture_next_line(self):
        # Delhivery demo labels print a value-less "ORDER #" line; the old
        # patterns captured the next line's first word ("SHIPMENT").
        order_id = self._validator().get_order_id(
            "Delhivery",
            "ORDER #\nSHIPMENT WEIGHT : 2.00 KG",
            ["1612603415612", "109192686925"],
            "",
        )
        self.assertEqual(order_id, "1612603415612")

    def test_generic_word_capture_is_skipped(self):
        order_id = self._validator().get_order_id(
            "Ekart Logistics Surface",
            "ORDER # : Shipping\nORDER # : 9601937641",
            [],
            "",
        )
        self.assertEqual(order_id, "9601937641")

    def test_delhivery_partner_match_is_case_insensitive(self):
        order_id = self._validator().get_order_id(
            "delhivery",
            "ORDER # : 1612603415612",
            ["1612603415612", "109192686925"],
            "",
        )
        self.assertEqual(order_id, "1612603415612")


class GenericFallbackTests(SimpleTestCase):
    def test_unknown_layout_with_order_line_still_extracts(self):
        order_id = PDFValidator().get_order_id(
            "SomeNewCourier",
            "ORDER ID : XYZ789\nAWB # : 123456789012",
            [],
            "",
        )
        self.assertEqual(order_id, "XYZ789")

    def test_shipment_number_line_extracts(self):
        order_id = PDFValidator().get_order_id(
            "SomeNewCourier",
            "Shipment Number : SF12345\nAWB # : 123456789012",
            [],
            "",
        )
        self.assertEqual(order_id, "SF12345")


class AwbLabelWordTests(SimpleTestCase):
    def test_tracking_reference_line_yields_number_not_word(self):
        # Exact case from the bug report: the AWB column showed "Reference".
        awb = extract_awb(
            "COURIER : Ekart Logistics Surface\nTracking Reference: SRTP2405552569",
            ["SRTP2405552569"],
        )
        self.assertEqual(awb, "SRTP2405552569")

    def test_plain_awb_label_still_extracts(self):
        awb = extract_awb("AWB # : SRTP2405552569", ["SRTP2405552569"])
        self.assertEqual(awb, "SRTP2405552569")


class OrderMismatchTests(SimpleTestCase):
    def test_different_ids_are_a_mismatch(self):
        # Exact case from the bug report: the label is for order 9601937641
        # but the record was accepted against order 9167035350.
        self.assertTrue(_is_order_mismatch("9601937641", "9167035350"))

    def test_same_id_matches_case_insensitively(self):
        self.assertFalse(_is_order_mismatch("abc123", "ABC123"))

    def test_missing_side_is_not_a_proven_mismatch(self):
        self.assertFalse(_is_order_mismatch(None, "9167035350"))
        self.assertFalse(_is_order_mismatch("9601937641", ""))
        self.assertFalse(_is_order_mismatch(None, None))
