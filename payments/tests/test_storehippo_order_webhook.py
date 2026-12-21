import hashlib
import hmac
import json

from django.test import TestCase
from django.urls import reverse

from payments.models import StoreHippoOrderEvent


def sign(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class StoreHippoOrderWebhookTests(TestCase):
    def setUp(self):
        self.url = reverse("storehippo-order-webhook")
        self.payload = {
            "order_id": "SH-1001",
            "email": "buyer@example.com",
            "phone": "9876543210",
            "grand_total": "199.00",
            "customer": {"first_name": "Test", "last_name": "Buyer"},
            "shipping_address": {"city": "Mumbai", "zip": "400001", "phone": "9876543210"},
        }
        self.body = json.dumps(self.payload).encode()

    def test_valid_secret_query_stores_event(self):
        with self.settings(STOREHIPPO_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url + "?secret=test-secret",
                data=self.body, content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        event = StoreHippoOrderEvent.objects.get()
        self.assertEqual(event.payload["order_id"], "SH-1001")
        self.assertEqual(event.payload["phone"], "9876543210")
        self.assertEqual(str(event.customer_ip), "127.0.0.1")

    def test_valid_signature_header_stores_event(self):
        with self.settings(STOREHIPPO_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
                HTTP_X_STOREHIPPO_SIGNATURE=sign("test-secret", self.body),
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StoreHippoOrderEvent.objects.count(), 1)

    def test_bad_signature_rejected(self):
        with self.settings(STOREHIPPO_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
                HTTP_X_STOREHIPPO_SIGNATURE="wrong",
            )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(StoreHippoOrderEvent.objects.count(), 0)

    def test_no_secret_accepts_for_local_dev(self):
        with self.settings(STOREHIPPO_ORDER_WEBHOOK_SECRET=""):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StoreHippoOrderEvent.objects.count(), 1)

    def test_invalid_json_rejected(self):
        response = self.client.post(
            self.url, data=b"not-json", content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
