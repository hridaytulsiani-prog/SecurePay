import base64
import hashlib
import hmac
import json

from django.test import TestCase
from django.urls import reverse

from payments.models import ShopifyOrderEvent


def sign(secret, body):
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


class ShopifyOrderWebhookTests(TestCase):
    def setUp(self):
        self.url = reverse("shopify-order-webhook")
        self.payload = {
            "id": 600000001,
            "name": "#1001",
            "email": "buyer@example.com",
            "phone": "9876543210",
            "total_price": "199.00",
            "customer": {"first_name": "Test", "last_name": "Buyer"},
            "shipping_address": {"city": "Mumbai", "zip": "400001", "phone": "9876543210"},
        }
        self.body = json.dumps(self.payload).encode()

    def test_valid_signature_stores_event(self):
        with self.settings(SHOPIFY_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
                HTTP_X_SHOPIFY_HMAC_SHA256=sign("test-secret", self.body),
                HTTP_X_SHOPIFY_TOPIC="orders/create",
                HTTP_X_SHOPIFY_SHOP_DOMAIN="test-store.myshopify.com",
            )
        self.assertEqual(response.status_code, 200)
        event = ShopifyOrderEvent.objects.get()
        self.assertEqual(event.topic, "orders/create")
        self.assertEqual(event.payload["name"], "#1001")
        self.assertEqual(event.payload["phone"], "9876543210")
        self.assertEqual(str(event.customer_ip), "127.0.0.1")

    def test_bad_signature_rejected(self):
        with self.settings(SHOPIFY_ORDER_WEBHOOK_SECRET="test-secret"):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
                HTTP_X_SHOPIFY_HMAC_SHA256="wrong",
            )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(ShopifyOrderEvent.objects.count(), 0)

    def test_no_secret_accepts_for_local_dev(self):
        with self.settings(SHOPIFY_ORDER_WEBHOOK_SECRET=""):
            response = self.client.post(
                self.url, data=self.body, content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ShopifyOrderEvent.objects.count(), 1)

    def test_bad_json_rejected(self):
        with self.settings(SHOPIFY_ORDER_WEBHOOK_SECRET=""):
            response = self.client.post(
                self.url, data="{not-json", content_type="application/json",
            )
        self.assertEqual(response.status_code, 400)

    def test_needs_post(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)

