"""Omniware settlement tracking: guide section 10 wired into our records."""
import json
from decimal import Decimal
from unittest.mock import patch

import requests
from django.test import TestCase, override_settings

from payments.adapters.omniware import OmniwareError, get_settlement_details, get_settlements
from payments.models import (
    CustomerInfo,
    MerchantInfo,
    OrderInfo,
    PaymentAttempt,
    SettlementRecord,
)
from payments.services.settlements import process_due_settlements, sync_omniware_settlement_record


def _ok_response(payload):
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps(payload).encode()
    response.headers["Content-Type"] = "application/json"
    return response


@override_settings(
    OMNIWARE_API_KEY="test-key",
    OMNIWARE_SALT="test-salt",
    OMNIWARE_BASE_URL="https://pgbiz.omniware.in",
)
class OmniwareSettlementAdapterTests(TestCase):
    def test_details_posts_to_details_endpoint(self):
        with patch("payments.adapters.omniware.requests.post") as post:
            post.return_value = _ok_response({"data": []})
            _req, resp = get_settlement_details({"order_id": "ESP1"})
        called_url = post.call_args[0][0]
        self.assertTrue(called_url.endswith("/v2/getsettlementdetails"), called_url)
        self.assertEqual(resp["data"], [])

    def test_list_posts_to_settlements_endpoint(self):
        with patch("payments.adapters.omniware.requests.post") as post:
            post.return_value = _ok_response({"data": [{"settlement_id": 10075}]})
            _req, resp = get_settlements({"completed": "y"})
        called_url = post.call_args[0][0]
        self.assertTrue(called_url.endswith("/v2/getsettlements"), called_url)
        self.assertEqual(resp["data"][0]["settlement_id"], 10075)


@override_settings(
    DEBUG=True,
    PAYMENT_PROVIDER="omniware",
    OMNIWARE_API_KEY="test-key",
    OMNIWARE_SALT="test-salt",
    OMNIWARE_BASE_URL="https://pgbiz.omniware.in",
)
class OmniwareSettlementSyncTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-settle-key",
            merchant_salt="merchant-settle-salt",
            merchant_name="Settle Store",
            merchant_email="settle@example.com",
            merchant_phone="9999999999",
            merchant_address="Pune",
            password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Settle Customer",
            customer_email="customer@example.com",
            customer_phone="8888888888",
            customer_address="Pune",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-SETTLE-1",
            order_amount=Decimal("2.06"),
            order_currency="INR",
            order_status="paid",
            payment_state="FUNDS_HELD",
            customer_info=customer,
        )
        self.attempt = PaymentAttempt.objects.create(
            order=self.order,
            provider="omniware",
            provider_order_id="ESP1234567890ABCD",
            provider_transaction_id="HDMASC2746901262",
            status=PaymentAttempt.STATUS_SUCCESS,
        )
        self.record = SettlementRecord.objects.create(
            order=self.order,
            provider="omniware",
        )

    def _detail_row(self, **overrides):
        row = {
            "transaction_id": "HDMASC2746901262",
            "order_id": "225495",
            "settlement_id": 27837,
            "bank_reference": "710061536126",
            "settlement_datetime": "2017-09-28 13:36:19",
            "completed": "y",
            "gross_transaction_amount": "2.06",
            "tdr_amount": "0.06",
            "tax_on_tdr_amount": "0.00",
            "amount_reimbursed": "2.00",
        }
        row.update(overrides)
        return row

    def test_settled_row_records_payout_facts(self):
        with patch("payments.services.settlements.get_settlement_details") as details:
            details.return_value = ({"api_key": "k"}, {"data": [self._detail_row()]})
            result = sync_omniware_settlement_record(self.record)
        self.assertEqual(result.status, SettlementRecord.STATUS_SETTLED)
        self.assertEqual(result.bank_reference, "710061536126")
        self.assertEqual(result.settlement_id, "27837")
        self.assertEqual(result.gross_amount, Decimal("2.06"))
        self.assertEqual(result.fee_amount, Decimal("0.06"))
        self.assertEqual(result.net_amount, Decimal("2.00"))
        self.assertIsNotNone(result.settled_at)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_state, "SETTLED")
        self.assertTrue(
            self.order.ledger_entries.filter(entry_type="SETTLEMENT", reference="27837").exists()
        )
        sent_payload = details.call_args[0][0]
        self.assertEqual(sent_payload["order_id"], "ESP1234567890ABCD")
        self.assertEqual(sent_payload["transaction_id"], "HDMASC2746901262")

    def test_blank_bank_reference_stays_pending(self):
        with patch("payments.services.settlements.get_settlement_details") as details:
            details.return_value = (
                {"api_key": "k"},
                {"data": [self._detail_row(bank_reference="", settlement_datetime=None)]},
            )
            result = sync_omniware_settlement_record(self.record)
        self.assertEqual(result.status, SettlementRecord.STATUS_PENDING)
        self.assertEqual(result.bank_reference, "")
        self.assertNotEqual(
            OrderInfo.objects.get(pk=self.order.pk).payment_state, "SETTLED"
        )

    def test_no_record_found_stays_pending_without_error(self):
        with patch("payments.services.settlements.get_settlement_details") as details:
            details.side_effect = OmniwareError(
                'Omniware request failed: HTTP 404, body={"error": {"code": 404, "message": "No record found"}}'
            )
            result = sync_omniware_settlement_record(self.record)
        self.assertEqual(result.status, SettlementRecord.STATUS_PENDING)
        self.assertEqual(result.error, "")
        self.assertIsNotNone(result.last_checked_at)

    def test_run_dispatches_omniware_records_to_gateway(self):
        with patch("payments.services.settlements.get_settlement_details") as details:
            details.return_value = ({"api_key": "k"}, {"data": [self._detail_row()]})
            results = process_due_settlements(provider="omniware", merchant_id=self.merchant.id)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, SettlementRecord.STATUS_SETTLED)

    def test_non_omniware_records_keep_legacy_path(self):
        legacy = SettlementRecord.objects.create(order=self.order, provider="phonepe")
        self.record.delete()
        results = process_due_settlements(provider="phonepe", merchant_id=self.merchant.id)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, SettlementRecord.STATUS_PENDING)
        legacy.refresh_from_db()
        self.assertEqual(legacy.error, "")
