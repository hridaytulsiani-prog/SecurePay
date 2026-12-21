import hashlib
import hmac
import json

from django.test import TestCase
from django.urls import reverse

from payments.models import WixOrderEvent


def sign(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class WixOrderWebhookTests(TestCase):
    def setUp(self):
        self.url = reverse("wix-order-webhook")
        self.payload = {
            "orderId": "WIX-1001",
            "number": "1001",
            "email": "buyer@example.com",
            "buyerInfo": {
                "contactDetails": {
                    "firstName": "Test",
                    "lastName": "Buyer",
                    "phone": "9876543210",
                    "email": "buyer@example.com",
                },
            },
            "priceSummary": {"total": "199.00"},
            "shippingInfo": {"city": "Mumbai", "zip": "400001"},
        }
        self.body = json.dumps(self.payload).encode()

    def test_valid_secret_query_stores_event(self):
        with self.settings(WIX_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url + "?secret=test-secret",
                data=self.body, content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        event = WixOrderEvent.objects.get()
        self.assertEqual(event.payload["orderId"], "WIX-1001")

    def test_valid_signature_header_stores_event(self):
        with self.settings(WIX_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
                HTTP_X_WIX_SIGNATURE=sign("test-secret", self.body),
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(WixOrderEvent.objects.count(), 1)

    def test_bad_signature_rejected(self):
        with self.settings(WIX_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
                HTTP_X_WIX_SIGNATURE="wrong",
            )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(WixOrderEvent.objects.count(), 0)

    def test_no_secret_accepts_for_local_dev(self):
        with self.settings(WIX_ORDER_WEBHOOK_SECRET=""):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(WixOrderEvent.objects.count(), 1)

    def test_invalid_json_rejected(self):
        response = self.client.post(
            self.url, data=b"not-json", content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
