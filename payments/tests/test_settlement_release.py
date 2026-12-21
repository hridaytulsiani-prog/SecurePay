"""Delivery + 12h confirmation window before the Omniware split call."""
import hashlib
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import requests
from django.test import TestCase, override_settings

from payments.models import (
    CustomerInfo,
    MerchantInfo,
    MerchantProviderProfile,
    OrderInfo,
    PaymentAttempt,
    SettlementRecord,
)
from payments.services.settlement_release import (
    actual_delivery_at,
    process_due_releases,
    refresh_release_eligibility,
)
from tracking.models import Shipment, TrackingSnapshot
from django.utils import timezone


def _ok_split(payload):
    return ({"api_key": "k", **payload}, {"status": "accepted"})


@override_settings(
    SETTLEMENT_CONFIRMATION_HOURS=12,
    OMNIWARE_API_KEY="test-key",
    OMNIWARE_SALT="test-salt",
    OMNIWARE_BASE_URL="https://pgbiz.omniware.in",
)
class SettlementReleaseTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-release-key",
            merchant_salt="merchant-release-salt",
            merchant_name="Release Store",
            merchant_email="release@example.com",
            merchant_phone="9999999999",
            merchant_address="Pune",
            password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Release Customer",
            customer_email="customer@example.com",
            customer_phone="8888888888",
            customer_address="Pune",
        )
        self.shipment = Shipment.objects.create(status="CREATED")
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-RELEASE-1",
            order_amount=Decimal("1000.00"),
            order_currency="INR",
            order_status="paid",
            payment_state="FUNDS_HELD",
            customer_info=customer,
            shipment_id=self.shipment,
            payment_provider="omniware",
        )
        self.attempt = PaymentAttempt.objects.create(
            order=self.order,
            provider="omniware",
            provider_order_id="ESP1234567890ABCD",
            provider_transaction_id="HDMASC2746901262",
            status=PaymentAttempt.STATUS_SUCCESS,
        )
        self.record = SettlementRecord.objects.create(order=self.order, provider="omniware")
        MerchantProviderProfile.objects.create(
            merchant=self.merchant,
            provider="omniware",
            vendor_code="VD1234561",
            provider_account_id="94492",
            vendor_status=MerchantProviderProfile.STATUS_APPROVED,
        )

    def test_no_delivery_stays_waiting_and_never_splits(self):
        record, delivered_at = refresh_release_eligibility(self.order)
        self.assertIsNone(delivered_at)
        self.assertIsNone(record.eligible_at)
        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            results = process_due_releases(provider="omniware")
        split.assert_not_called()
        self.assertEqual(results, [])

    def test_delivery_plus_12h_fires_split_once(self):
        TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=timezone.now() - timedelta(hours=13),
        )
        record, delivered_at = refresh_release_eligibility(self.order)
        self.assertIsNotNone(delivered_at)
        self.assertLess(record.eligible_at, timezone.now())

        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            results = process_due_releases(provider="omniware")
            rerun = process_due_releases(provider="omniware")
        self.assertEqual(split.call_count, 1)
        sent_payload = split.call_args[0][0]
        self.assertEqual(sent_payload["order_id"], "ESP1234567890ABCD")
        self.assertIn('"vendors"', sent_payload["split_info"])
        self.assertIn("VD1234561", sent_payload["split_info"])
        self.assertIn("split_amount_percentage", sent_payload["split_info"])
        self.assertEqual(len(results), 1)
        self.assertEqual(rerun, [])

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_state, "SETTLEMENT_ELIGIBLE")
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, SettlementRecord.STATUS_PROCESSING)
        self.assertTrue(self.record.raw_response["split_sent"])

    def test_recent_delivery_is_not_due_yet(self):
        self.shipment.add_history("DELIVERED")
        record, delivered_at = refresh_release_eligibility(self.order)
        self.assertIsNotNone(delivered_at)
        self.assertGreater(record.eligible_at, timezone.now())
        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            self.assertEqual(process_due_releases(provider="omniware"), [])
        split.assert_not_called()

    def test_delivery_date_move_pushes_split_date(self):
        snapshot = TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=timezone.now() - timedelta(hours=13),
        )
        record, _ = refresh_release_eligibility(self.order)
        first_eligible = record.eligible_at
        snapshot.delivered_at = timezone.now() - timedelta(hours=2)
        snapshot.save(update_fields=["delivered_at"])
        record, _ = refresh_release_eligibility(self.order)
        self.assertGreater(record.eligible_at, first_eligible)
        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            self.assertEqual(process_due_releases(provider="omniware"), [])
        split.assert_not_called()

    def test_refund_pending_order_is_skipped(self):
        TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=timezone.now() - timedelta(hours=13),
        )
        self.order.payment_state = "REFUND_PENDING"
        self.order.save(update_fields=["payment_state"])
        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            self.assertEqual(process_due_releases(provider="omniware"), [])
        split.assert_not_called()

    def test_delivered_snapshot_without_timestamp_still_starts_clock(self):
        TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=None,
            last_checked_at=timezone.now() - timedelta(hours=13),
        )
        record, delivered_at = refresh_release_eligibility(self.order)
        self.assertIsNotNone(delivered_at)
        self.assertLess(record.eligible_at, timezone.now())
        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            results = process_due_releases(provider="omniware")
        self.assertEqual(split.call_count, 1)
        self.assertEqual(len(results), 1)

    def test_split_payload_matches_gateway_spec(self):
        from payments.adapters.omniware import split_transaction

        def ok_response(payload):
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps({"status": "success"}).encode()
            response.headers["Content-Type"] = "application/json"
            return response

        split_info = json.dumps(
            {"vendors": [{"vendor_code": "VD1234561", "split_amount_percentage": "100"}]},
            separators=(",", ":"),
        )
        with patch("payments.adapters.omniware.requests.post") as post:
            post.return_value = ok_response({})
            form, _ = split_transaction({"order_id": "ESP1234567890ABCD", "split_info": split_info})
        self.assertEqual(set(form.keys()), {"api_key", "order_id", "split_info", "hash"})
        expected = hashlib.sha512(
            "|".join(["test-salt", "test-key", "ESP1234567890ABCD", split_info]).encode()
        ).hexdigest().upper()
        self.assertEqual(form["hash"], expected)
        called_url = post.call_args[0][0]
        self.assertTrue(called_url.endswith("/v2/splitsettlementrequest"), called_url)

    def _make_dummy_order(self):
        from tracking.models import Shipment

        shipment = Shipment.objects.create(status="CREATED")
        order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-RELEASE-DUMMY",
            order_amount=Decimal("50.00"),
            order_currency="INR",
            order_status="paid",
            payment_state="FUNDS_HELD",
            customer_info=self.order.customer_info,
            shipment_id=shipment,
            payment_provider="mock_omniware",
        )
        PaymentAttempt.objects.create(
            order=order,
            provider="mock_omniware",
            provider_order_id="MOCK123456",
            provider_transaction_id="DEMOC9A94271",
            status=PaymentAttempt.STATUS_SUCCESS,
        )
        record = SettlementRecord.objects.create(order=order, provider="mock_omniware")
        TrackingSnapshot.objects.create(
            shipment=shipment,
            awb=shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=timezone.now() - timedelta(hours=13),
        )
        return order, record

    def test_dummy_payment_gets_simulated_split_without_gateway(self):
        order, record = self._make_dummy_order()
        with patch(
            "payments.services.settlement_release.split_transaction"
        ) as split:
            results = process_due_releases()
        split.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.payment_state, "SETTLEMENT_ELIGIBLE")
        record.refresh_from_db()
        self.assertEqual(record.status, SettlementRecord.STATUS_PROCESSING)
        self.assertTrue(record.raw_response["split_sent"])
        self.assertTrue(record.raw_response["split_response"]["mock"])

    def test_test_split_call_simulates_dummy_order(self):
        from io import StringIO

        from django.core.management import call_command

        self._make_dummy_order()
        out = StringIO()
        call_command("test_split_call", order="ORDER-RELEASE-DUMMY", stdout=out)
        self.assertIn("SIMULATED", out.getvalue())

    def test_force_due_fires_with_future_eligible_and_keeps_date_stable(self):
        from payments.services.settlement_release import stamp_force_due

        TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=timezone.now(),
        )
        record, _ = refresh_release_eligibility(self.order)
        self.assertGreater(record.eligible_at, timezone.now())
        before = record.eligible_at
        stamp_force_due(self.order, reason="test")
        self.order.refresh_from_db()
        record.refresh_from_db()
        # Displayed deadline untouched...
        self.assertEqual(record.eligible_at, before)
        with patch(
            "payments.services.settlement_release.split_transaction", side_effect=_ok_split
        ) as split:
            results = process_due_releases(provider="omniware")
        self.assertEqual(split.call_count, 1)
        self.assertEqual(len(results), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_state, "SETTLEMENT_ELIGIBLE")
        record.refresh_from_db()
        self.assertTrue(record.raw_response["split_sent"])
        # ...and the one-shot marker is consumed by the split result.
        self.assertNotIn("tat", record.raw_response)

    def test_sync_preserves_force_due_marker(self):
        from payments.services.settlements import apply_settlement_status
        from payments.services.settlement_release import stamp_force_due

        TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=timezone.now(),
        )
        record, _ = refresh_release_eligibility(self.order)
        stamp_force_due(self.order, reason="test")
        result = apply_settlement_status(record, {"status": "PENDING"}, source="test")
        self.assertEqual(result.status, SettlementRecord.STATUS_PENDING)
        self.assertTrue(result.raw_response["tat"]["force_due"])

    def test_actual_delivery_prefers_snapshot_over_history(self):
        self.shipment.add_history("DELIVERED")
        snapshot_at = timezone.now() - timedelta(hours=20)
        TrackingSnapshot.objects.create(
            shipment=self.shipment,
            awb=self.shipment.awb,
            normalized_status="DELIVERED",
            current_status="Delivered",
            delivered_at=snapshot_at,
        )
        self.assertEqual(actual_delivery_at(self.order), snapshot_at)
