from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

import json
from unittest.mock import patch

import requests

from payments.adapters.omniware import (
    OmniwareError,
    _base_url,
    _post_form,
    generate_hash,
    verify_response_hash,
)
from payments.api.v1.omniware import process_omniware_callback
from payments.models import CheckoutSession, CustomerInfo, MerchantInfo, OrderInfo, PaymentAttempt, SettlementRecord


@override_settings(
    DEBUG=True,
    PAYMENT_PROVIDER="mock_omniware",
    OMNIWARE_SALT="test-omniware-salt",
    SECUREPAY_CHECKOUT_BASE_URL="http://localhost:5173/checkout",
)
class MockOmniwareFlowTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-key",
            merchant_salt="merchant-salt",
            merchant_name="Test Store",
            merchant_email="store@example.com",
            merchant_phone="9999999999",
            merchant_address="Mumbai",
            password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Test Customer",
            customer_email="customer@example.com",
            customer_phone="8888888888",
            customer_address="Pune",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-1001",
            order_amount=Decimal("499.00"),
            order_currency="INR",
            order_status="pending",
            payment_state="CREATED",
            customer_info=customer,
        )
        self.session = CheckoutSession.objects.create(
            merchant=self.merchant,
            merchant_key=self.merchant.merchant_key,
            customer_snapshot={
                "name": customer.customer_name,
                "email": customer.customer_email,
                "phone": customer.customer_phone,
                "address": customer.customer_address,
            },
            order_snapshot={"order_id": self.order.merchant_order_id, "amount": "499.00", "currency": "INR"},
            status=CheckoutSession.STATUS_CREATED,
        )

    def test_hash_rejects_tampering(self):
        payload = {"order_id": "ABC", "amount": "499.00"}
        payload["hash"] = generate_hash(payload, "test-omniware-salt")
        self.assertTrue(verify_response_hash(payload, "test-omniware-salt"))
        payload["amount"] = "1.00"
        self.assertFalse(verify_response_hash(payload, "test-omniware-salt"))
        payload.pop("hash")
        self.assertFalse(verify_response_hash(payload, "test-omniware-salt"))

    def test_payment_response_carries_redirect_url(self):
        start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        self.assertEqual(start.status_code, 200)
        body = start.json()
        self.assertTrue(body["payment_url"])
        self.assertEqual(body["payment_url"], body["mock_control_url"])

    def test_mock_success_updates_attempt_and_order(self):
        start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        self.assertEqual(start.status_code, 200)
        self.assertTrue(start.json()["mock"])
        self.assertEqual(start.json()["payment_mode"], "UPI_QR")
        self.assertTrue(start.json()["mock_control_url"])
        attempt = PaymentAttempt.objects.get(id=start.json()["attempt_id"])

        result = self.client.post(
            reverse("mock-omniware-payment", args=[attempt.provider_uuid]),
            {"outcome": "success"},
        )
        self.assertEqual(result.status_code, 302)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentAttempt.STATUS_SUCCESS)
        self.assertEqual(self.order.payment_state, "FUNDS_HELD")
        self.assertEqual(self.order.order_status, "paid")
        self.assertEqual(self.order.ledger_entries.count(), 1)
        record = SettlementRecord.objects.get(order=self.order)
        self.assertEqual(record.provider, "mock_omniware")
        self.assertEqual(record.status, SettlementRecord.STATUS_PENDING)

        status = self.client.get(reverse("checkout-session-payment-status", args=[self.session.session_id]))
        self.assertEqual(status.json()["status"], PaymentAttempt.STATUS_SUCCESS)

        second_start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        self.assertEqual(second_start.status_code, 409)

    def test_only_a_successful_payment_notifies_shopify(self):
        start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        attempt = PaymentAttempt.objects.get(id=start.json()["attempt_id"])
        with patch("payments.api.v1.omniware.notify_order_paid") as notify, \
                patch("payments.api.v1.omniware.notify_order_placed") as placed:
            for outcome, expected_calls in (("pending", 0), ("success", 1)):
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        reverse("mock-omniware-payment", args=[attempt.provider_uuid]),
                        {"outcome": outcome},
                    )
                self.assertEqual(notify.call_count, expected_calls)
        notify.assert_called_once_with(self.session)
        placed.assert_called_once_with(self.order, self.session)

    def test_callback_rejects_amount_mismatch(self):
        start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        attempt = PaymentAttempt.objects.get(id=start.json()["attempt_id"])
        payload = {
            "order_id": attempt.provider_order_id,
            "transaction_id": "TXN1",
            "amount": "1.00",
            "currency": "INR",
            "response_code": "0",
        }
        payload["hash"] = generate_hash(payload, "test-omniware-salt")
        with self.assertRaisesMessage(ValueError, "amount does not match"):
            process_omniware_callback(payload)


@override_settings(
    OMNIWARE_API_KEY="test-key",
    OMNIWARE_SALT="test-salt",
)
class OmniwareBaseUrlTests(TestCase):
    """A bare-host OMNIWARE_BASE_URL must never reach requests schemeless."""

    @override_settings(OMNIWARE_BASE_URL="pgbiz.omniware.in")
    def test_bare_host_gets_https_scheme(self):
        self.assertEqual(_base_url(), "https://pgbiz.omniware.in")

    @override_settings(OMNIWARE_BASE_URL="pgbiz.omniware.in/")
    def test_trailing_slash_is_stripped(self):
        self.assertEqual(_base_url(), "https://pgbiz.omniware.in")

    @override_settings(OMNIWARE_BASE_URL="https://pg.omniware.example/v2/")
    def test_full_url_is_used_as_is(self):
        self.assertEqual(_base_url(), "https://pg.omniware.example/v2")

    @override_settings(OMNIWARE_BASE_URL="")
    def test_missing_base_url_is_a_readable_error(self):
        with self.assertRaisesMessage(OmniwareError, "OMNIWARE_BASE_URL is not configured"):
            _post_form("/v2/addvendor", {"vendor_code": "ESP1ABC"})

    @override_settings(OMNIWARE_BASE_URL="pgbiz.omniware.in")
    def test_connection_failure_is_a_readable_error(self):
        with patch("payments.adapters.omniware.requests.post") as post:
            post.side_effect = requests.ConnectionError("dns failure")
            with self.assertRaisesMessage(OmniwareError, "Could not reach Omniware at https://pgbiz.omniware.in"):
                _post_form("/v2/addvendor", {"vendor_code": "ESP1ABC"})


@override_settings(
    OMNIWARE_API_KEY="test-key",
    OMNIWARE_SALT="test-salt",
    OMNIWARE_BASE_URL="https://pgbiz.omniware.in",
)
class OmniwareVendorHashTests(TestCase):
    """Vendor APIs answer with bare {"data": ...} and no response hash."""

    def _ok_response(self, payload):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(payload).encode()
        response.headers["Content-Type"] = "application/json"
        return response

    def test_vendor_call_accepts_hashless_success(self):
        from payments.adapters.omniware import add_vendor
        with patch("payments.adapters.omniware.requests.post") as post:
            post.return_value = self._ok_response({"data": {"code": "SUCCESS", "account_id": "26"}})
            _req, resp = add_vendor({"vendor_code": "ESP1ABC", "vendor_name": "Acme"})
        self.assertEqual(resp["data"]["account_id"], "26")

    def test_tampered_hash_is_still_rejected(self):
        payload = {"order_id": "X", "amount": "1.00"}
        payload["hash"] = generate_hash(payload, "test-salt")
        payload["amount"] = "2.00"
        with patch("payments.adapters.omniware.requests.post") as post:
            post.return_value = self._ok_response(payload)
            with self.assertRaisesMessage(OmniwareError, "response hash verification failed"):
                _post_form("/v2/paymentstatus", {"order_id": "X"})

    def test_hashless_success_is_accepted(self):
        with patch("payments.adapters.omniware.requests.post") as post:
            post.return_value = self._ok_response({"data": {"code": "SUCCESS"}})
            _req, resp = _post_form("/v2/paymentstatus", {"order_id": "X"})
        self.assertEqual(resp["data"]["code"], "SUCCESS")

    def test_non_json_success_says_so_plainly(self):
        with patch("payments.adapters.omniware.requests.post") as post:
            response = requests.Response()
            response.status_code = 200
            response._content = b"<html>not the gateway</html>"
            response.headers["Content-Type"] = "text/html"
            post.return_value = response
            with self.assertRaisesMessage(OmniwareError, "non-JSON response"):
                _post_form("/v2/paymentstatus", {"order_id": "X"})
@override_settings(
    DEBUG=True,
    PAYMENT_PROVIDER="omniware",
    OMNIWARE_API_KEY="test-api-key",
    OMNIWARE_SALT="test-omniware-salt",
    OMNIWARE_BASE_URL="https://pgbiz.omniware.in",
    SECUREPAY_CHECKOUT_BASE_URL="http://localhost:5173/checkout",
)
class RealOmniwarePaymentInitTests(TestCase):
    """Direct v2/paymentrequest: server signs the form, browser POSTs it."""

    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-key",
            merchant_salt="merchant-salt",
            merchant_name="Test Store",
            merchant_email="store@example.com",
            merchant_phone="9999999999",
            merchant_address="Pune",
            password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Test Customer",
            customer_email="customer@example.com",
            customer_phone="8888888888",
            customer_address="Pune",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-1001",
            order_amount=Decimal("499.00"),
            order_currency="INR",
            order_status="pending",
            payment_state="CREATED",
            customer_info=customer,
        )
        self.session = CheckoutSession.objects.create(
            merchant=self.merchant,
            merchant_key=self.merchant.merchant_key,
            customer_snapshot={"name": "T", "email": "c@example.com", "phone": "8888888888", "address": "Pune"},
            order_snapshot={"order_id": self.order.merchant_order_id, "amount": "499.00", "currency": "INR"},
            status=CheckoutSession.STATUS_CREATED,
        )

    def test_direct_paymentrequest_returns_signed_form(self):
        start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        self.assertEqual(start.status_code, 200)
        body = start.json()
        self.assertTrue(body["payment_form_url"].endswith("/v2/paymentrequest"))
        fields = body["payment_form_fields"]
        self.assertEqual(fields["order_id"], PaymentAttempt.objects.get(id=body["attempt_id"]).provider_order_id)
        self.assertIn("hash", fields)
        self.assertEqual(fields["address_line_1"], "Pune")
        self.assertEqual(fields["split_enforce_strict"], "n")
        attempt = PaymentAttempt.objects.get(id=body["attempt_id"])
        self.assertEqual(attempt.response_payload["payment_form_url"], body["payment_form_url"])

    def test_payment_request_sends_upi_first_options(self):
        with patch("payments.api.v1.omniware.build_payment_request_form") as api:
            api.return_value = ("https://pgbiz.omniware.in/v2/paymentrequest", {"order_id": "X", "payment_options": "upi,cc", "hash": "H"})
            self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        sent = api.call_args[0][0]
        self.assertTrue(sent["payment_options"].split(",")[0] == "upi", sent.get("payment_options"))
        self.assertIn("upi", sent["payment_options"].split(","))

    def test_missing_api_key_still_fails_cleanly(self):
        with patch("payments.api.v1.omniware.build_payment_request_form") as api:
            api.side_effect = OmniwareError("OMNIWARE_API_KEY is not configured")
            start = self.client.post(reverse("checkout-session-payment", args=[self.session.session_id]))
        self.assertEqual(start.status_code, 502)
        self.assertIn("OMNIWARE_API_KEY", start.json()["error"])
@override_settings(
    DEBUG=True,
    PAYMENT_PROVIDER="omniware",
    OMNIWARE_SALT="test-omniware-salt",
    SECUREPAY_CHECKOUT_BASE_URL="http://localhost:5173/checkout",
)
class RealOmniwarePaymentIntentTests(TestCase):
    """Fetch Intent URL API: per-order UPI intent + optional QR image."""

    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-key",
            merchant_salt="merchant-salt",
            merchant_name="Test Store",
            merchant_email="store@example.com",
            merchant_phone="9999999999",
            merchant_address="Pune",
            password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Test Customer",
            customer_email="customer@example.com",
            customer_phone="8888888888",
            customer_address="Pune",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-2002",
            order_amount=Decimal("10.02"),
            order_currency="INR",
            order_status="pending",
            payment_state="CREATED",
            customer_info=customer,
        )
        self.session = CheckoutSession.objects.create(
            merchant=self.merchant,
            merchant_key=self.merchant.merchant_key,
            customer_snapshot={"name": "T", "email": "c@example.com", "phone": "8888888888", "address": "Pune"},
            order_snapshot={"order_id": self.order.merchant_order_id, "amount": "10.02", "currency": "INR"},
            status=CheckoutSession.STATUS_CREATED,
        )
        self.url = reverse("checkout-session-payment-intent", args=[self.session.session_id])

    def test_intent_with_qr_returns_both(self):
        guide_response = {
            "data": {
                "upi_intent_url": "upi://pay?pa=test@bank&am=10.02&tn=ORDER-2002",
                "qr_code": "data:image/png;base64,AAA",
                "payment_request_id": 369155117,
                "order_id": "ORDER-2002",
            }
        }
        with patch("payments.api.v1.omniware.create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, guide_response)
            start = self.client.post(self.url)
        self.assertEqual(start.status_code, 200)
        body = start.json()
        self.assertEqual(body["upi_intent_url"], guide_response["data"]["upi_intent_url"])
        self.assertEqual(body["qr_code"], "data:image/png;base64,AAA")
        attempt = PaymentAttempt.objects.get(id=body["attempt_id"])
        self.assertEqual(attempt.provider_uuid, "369155117")

    def test_intent_without_qr_still_passes_for_fallback(self):
        guide_response = {"data": {"upi_intent_url": "upi://pay?pa=test@bank&am=10.02", "qr_code": None}}
        with patch("payments.api.v1.omniware.create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, guide_response)
            start = self.client.post(self.url)
        self.assertEqual(start.status_code, 200)
        self.assertEqual(start.json()["upi_intent_url"], guide_response["data"]["upi_intent_url"])
        self.assertEqual(start.json()["qr_code"], "")

    def test_empty_intent_fails_cleanly(self):
        with patch("payments.api.v1.omniware.create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, {"data": {}})
            start = self.client.post(self.url)
        self.assertEqual(start.status_code, 502)
        self.assertIn("UPI intent", start.json()["error"])

    def test_intent_hits_intent_endpoint(self):
        from payments.adapters import omniware as adapter
        with patch.object(adapter.requests, "post") as post:
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps({"data": {"upi_intent_url": "upi://pay?x=1"}}).encode()
            response.headers["Content-Type"] = "application/json"
            post.return_value = response
            with override_settings(OMNIWARE_API_KEY="k", OMNIWARE_SALT="s",
                                   OMNIWARE_BASE_URL="https://pgbiz.omniware.in"):
                adapter.create_payment_intent({"order_id": "X"})
        called_url = post.call_args[0][0]
        self.assertTrue(called_url.endswith("/v2/getpaymentrequestintenturl"), called_url)


@override_settings(
    DEBUG=True,
    PAYMENT_PROVIDER="omniware",
    OMNIWARE_API_KEY="test-api-key",
    OMNIWARE_SALT="test-omniware-salt",
    OMNIWARE_BASE_URL="https://pgbiz.omniware.in",
    OMNIWARE_MODE="TEST",
    SECUREPAY_CHECKOUT_BASE_URL="http://localhost:5173/checkout",
)
class OmniwareIntentPayloadTests(TestCase):
    """Rohith's mail: intent flow runs on LIVE with the browser return_url
    kept separate from the server-to-server transaction callback."""

    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-key",
            merchant_salt="merchant-salt",
            merchant_name="Test Store",
            merchant_email="store@example.com",
            merchant_phone="9999999999",
            merchant_address="Pune",
            password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Test Customer",
            customer_email="customer@example.com",
            customer_phone="8888888888",
            customer_address="Pune",
        )
        self.order = OrderInfo.objects.create(
            merchant=self.merchant,
            merchant_order_id="ORDER-3003",
            order_amount=Decimal("10.02"),
            order_currency="INR",
            order_status="pending",
            payment_state="CREATED",
            customer_info=customer,
        )
        self.session = CheckoutSession.objects.create(
            merchant=self.merchant,
            merchant_key=self.merchant.merchant_key,
            customer_snapshot={"name": "T", "email": "c@example.com", "phone": "8888888888", "address": "Pune"},
            order_snapshot={"order_id": self.order.merchant_order_id, "amount": "10.02", "currency": "INR"},
            status=CheckoutSession.STATUS_CREATED,
        )
        self.url = reverse("checkout-session-payment-intent", args=[self.session.session_id])

    def test_status_refresh_reconciles_a_missed_callback(self):
        from payments.api.v1 import omniware as omniware_views
        guide_response = {
            "data": {
                "upi_intent_url": "upi://pay?pa=test@bank&am=10.02",
                "qr_code": None,
                "payment_request_id": 1,
                "order_id": "ORDER-3003",
            }
        }
        with patch.object(omniware_views, "create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, guide_response)
            start = self.client.post(self.url)
        attempt = PaymentAttempt.objects.get(id=start.json()["attempt_id"])
        status_record = {
            "transaction_id": "TXN123",
            "order_id": attempt.provider_order_id,
            "amount": "10.02",
            "currency": "INR",
            "response_code": "0",
            "response_message": "SUCCESS",
            "payment_mode": "UPI",
            "payment_channel": "UPI",
        }
        with patch("payments.api.v1.omniware.get_payment_status") as status_api:
            status_api.return_value = ({"api_key": "k"}, {"data": [status_record]})
            check = self.client.get(
                reverse("checkout-session-payment-status", args=[self.session.session_id]) + "?refresh=1"
            )
        self.assertEqual(check.status_code, 200)
        self.assertEqual(check.json()["status"], PaymentAttempt.STATUS_SUCCESS)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentAttempt.STATUS_SUCCESS)
        self.assertEqual(self.order.order_status, "paid")

    def test_status_refresh_without_record_stays_pending(self):
        from payments.api.v1 import omniware as omniware_views
        guide_response = {
            "data": {
                "upi_intent_url": "upi://pay?pa=test@bank&am=10.02",
                "qr_code": None,
                "payment_request_id": 2,
                "order_id": "ORDER-3003",
            }
        }
        with patch.object(omniware_views, "create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, guide_response)
            self.client.post(self.url)
        with patch("payments.api.v1.omniware.get_payment_status") as status_api:
            status_api.return_value = ({"api_key": "k"}, {"data": []})
            check = self.client.get(
                reverse("checkout-session-payment-status", args=[self.session.session_id]) + "?refresh=1"
            )
        self.assertEqual(check.status_code, 200)
        self.assertEqual(check.json()["status"], PaymentAttempt.STATUS_PENDING)

    def test_intent_reuses_live_attempt_on_reload(self):
        from payments.api.v1 import omniware as omniware_views
        guide_response = {
            "data": {
                "upi_intent_url": "upi://pay?pa=test@bank&am=10.02",
                "qr_code": None,
                "payment_request_id": 7,
                "order_id": "ORDER-3003",
            }
        }
        with patch.object(omniware_views, "create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, guide_response)
            first = self.client.post(self.url)
            second = self.client.post(self.url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["attempt_id"], second.json()["attempt_id"])
        self.assertTrue(second.json().get("reused"))
        self.assertEqual(api.call_count, 1)

    def test_intent_payload_uses_live_mode(self):
        from payments.api.v1 import omniware as omniware_views
        guide_response = {
            "data": {
                "upi_intent_url": "upi://pay?pa=test@bank&am=10.02",
                "qr_code": None,
                "payment_request_id": 1,
                "order_id": "ORDER-3003",
            }
        }
        with patch.object(omniware_views, "create_payment_intent") as api:
            api.return_value = ({"api_key": "k"}, guide_response)
            start = self.client.post(self.url)
        self.assertEqual(start.status_code, 200)
        sent = api.call_args[0][0]
        self.assertEqual(sent["mode"], "LIVE")
        self.assertNotIn("webhooks/omniware", sent["return_url"])
        self.assertIn("payment-result", sent["return_url"])
        self.assertEqual(sent["return_url_failure"], sent["return_url"])
        self.assertEqual(sent["return_url_cancel"], sent["return_url"])
