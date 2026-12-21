import json

from django.test import TestCase
from django.urls import reverse

from payments.models import CheckoutSession, MerchantInfo, ShopifyOrderEvent, ShopifyPixelHit


class ShopifyPixelCollectTests(TestCase):
    def test_pixel_hit_returns_ok(self):
        response = self.client.post(
            reverse("shopify-pixel-collect"),
            data=json.dumps({
                "order_id": "1234567890",
                "order_name": "#1001",
                "amount": "199.00",
                "currency": "inr",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})

    def test_pixel_hit_is_stored(self):
        self.client.post(
            reverse("shopify-pixel-collect"),
            data=json.dumps({
                "order_id": "1234567890",
                "order_name": "#1001",
                "amount": "199.00",
            }),
            content_type="application/json",
        )
        hit = ShopifyPixelHit.objects.get()
        self.assertEqual(hit.order_id, "1234567890")
        self.assertEqual(hit.order_name, "#1001")
        self.assertEqual(hit.amount, "199.00")

    def test_pixel_hit_rejects_bad_json(self):
        response = self.client.post(
            reverse("shopify-pixel-collect"),
            data="{not-json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_pixel_hit_needs_post(self):
        response = self.client.get(reverse("shopify-pixel-collect"))
        self.assertEqual(response.status_code, 405)


class ShopifyStartPixelMergeTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-test-key",
            merchant_salt="merchant-test-salt",
            merchant_name="Custom Test Store",
            merchant_email="store@example.com",
            merchant_phone="9999999999",
            merchant_address="Mumbai",
            password="x" * 128,
        )

    def start_url(self, **params):
        base = reverse("shopify-start")
        query = {"merchant_key": self.merchant.merchant_key, "test_mode": "true"}
        query.update(params)
        return base + "?" + "&".join(f"{key}={value}" for key, value in query.items())

    def test_amount_only_with_pixel_asks_phone_only(self):
        self.client.post(
            reverse("shopify-pixel-collect"),
            data=json.dumps({"order_id": "1234567890", "order_name": "#1001", "amount": "199.00"}),
            content_type="application/json",
        )
        response = self.client.get(self.start_url(amount="199.00"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Phone number", response.content)
        self.assertIn(b"#1001", response.content)
        self.assertNotIn(b"Delivery address", response.content)

    def test_event_phone_skips_form_entirely(self):
        self.client.post(
            reverse("shopify-pixel-collect"),
            data=json.dumps({"order_id": "1234567890", "order_name": "#1001", "amount": "199.00"}),
            content_type="application/json",
        )
        ShopifyOrderEvent.objects.create(
            topic="orders/create",
            shop_domain="test-store.myshopify.com",
            payload={"id": 1234567890, "name": "#1001", "phone": "9999999999",
                      "total_price": "199.00",
                      "customer": {"first_name": "Kunal", "last_name": "Singh"},
                      "shipping_address": {"city": "Kolkata", "zip": "700003"}},
        )
        response = self.client.get(self.start_url(amount="199.00"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("session_id=", response["Location"])
        session = CheckoutSession.objects.get()
        self.assertEqual(session.customer_snapshot["name"], "Kunal Singh")
        self.assertEqual(session.customer_snapshot["phone"], "9999999999")
        self.assertIn("Kolkata", session.customer_snapshot["address"])
        self.assertIn("700003", session.customer_snapshot["address"])

    def test_event_phone_never_borrows_from_other_order(self):
        self.client.post(
            reverse("shopify-pixel-collect"),
            data=json.dumps({"order_id": "1234567890", "order_name": "#1001", "amount": "199.00"}),
            content_type="application/json",
        )
        ShopifyOrderEvent.objects.create(
            topic="orders/create",
            shop_domain="test-store.myshopify.com",
            payload={"id": 777, "name": "#2002", "phone": "1111111111"},
        )
        response = self.client.get(self.start_url(amount="199.00"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Phone number", response.content)

    def test_phone_submit_after_pixel_goes_to_qr(self):
        self.client.post(
            reverse("shopify-pixel-collect"),
            data=json.dumps({"order_id": "1234567890", "order_name": "#1001", "amount": "199.00"}),
            content_type="application/json",
        )
        response = self.client.get(self.start_url(
            order_id="%231001", amount="199.00", phone="8888888888",
        ))
        self.assertEqual(response.status_code, 302)
        self.assertIn("session_id=", response["Location"])

    def test_amount_only_without_pixel_asks_order(self):
        response = self.client.get(self.start_url(amount="199.00"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"order number", response.content)

    def test_event_fallback_needs_no_pixel(self):
        ShopifyOrderEvent.objects.create(
            topic="orders/create",
            shop_domain="test-store.myshopify.com",
            customer_ip="127.0.0.1",
            payload={"id": 1234567890, "name": "#1001", "phone": "9999999999",
                      "total_price": "199.00"},
        )
        response = self.client.get(self.start_url(amount="199.00"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("session_id=", response["Location"])

    def test_full_params_still_skip_form(self):
        response = self.client.get(self.start_url(
            order_id="%231001", amount="199.00", phone="8888888888",
        ))
        self.assertEqual(response.status_code, 302)
