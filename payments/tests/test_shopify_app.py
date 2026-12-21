import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings

from payments.models import MerchantInfo, ShopifyStore
from payments.services import shopify_app_paid

URL = "/payments/v1/shopify-app/store/"
SHOP = "demo-store.myshopify.com"
AUTH = {"HTTP_AUTHORIZATION": "Bearer s3cret"}


@override_settings(SHOPIFY_APP_SHARED_SECRET="s3cret")
class ShopifyAppStoreTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="mk", merchant_salt="salt", merchant_name="Demo",
            merchant_email="demo@example.com", merchant_phone="9999999999", password="x",
        )

    def post(self, headers=AUTH, **body):
        data = {"shop": SHOP, "merchant_key": "mk", "discount_percent": "", **body}
        return self.client.post(URL, json.dumps(data), content_type="application/json", **headers)

    def test_connect_then_read_back(self):
        self.assertEqual(self.post(discount_percent="5").status_code, 200)
        data = self.client.get(URL, {"shop": SHOP}, **AUTH).json()
        self.assertTrue(data["connected"])
        self.assertEqual(data["merchant_key"], "mk")
        self.assertEqual(data["discount_percent"], "5.00")
        self.assertIsNotNone(ShopifyStore.objects.get().installed_at)

    def test_empty_discount_is_off_and_resave_updates(self):
        self.post(discount_percent="5")
        self.assertEqual(self.post().json()["discount_percent"], "")
        self.assertEqual(ShopifyStore.objects.count(), 1)

    def test_bad_input_stores_nothing(self):
        for body in ({"merchant_key": "nope"}, {"discount_percent": "100"},
                     {"discount_percent": "NaN"}, {"shop": "evil.example.com"}):
            self.assertEqual(self.post(**body).status_code, 400, body)
        self.assertFalse(ShopifyStore.objects.exists())

    def test_wrong_or_missing_secret_is_refused(self):
        self.assertEqual(self.post(headers={}).status_code, 401)
        self.assertEqual(self.post(headers={"HTTP_AUTHORIZATION": "Bearer no"}).status_code, 401)
        with override_settings(SHOPIFY_APP_SHARED_SECRET=""):
            self.assertEqual(self.post(headers={"HTTP_AUTHORIZATION": "Bearer "}).status_code, 401)
        self.assertFalse(ShopifyStore.objects.exists())

    def place_order(self, **extra):
        order = {
            "id": 555, "name": "#1001", "currency": "INR", "payment_gateway_names": ["Cash on Delivery (COD)"],
            "total_price": "759.95", "subtotal_price": "749.95", "shipping_lines": [{"price": "10.00"}], **extra,
        }
        return self.client.post(
            "/payments/v1/shopify-app/order/", json.dumps({"shop": SHOP, "order": order}),
            content_type="application/json", **AUTH,
        )

    def pay(self, order="gid://shopify/OrderIdentity/555"):
        return self.client.get("/payments/v1/shopify-app/pay/", {"shop": SHOP, "order": order})

    def test_pay_link_waits_then_uses_server_amount(self):
        self.post(discount_percent="10")
        self.assertEqual(self.pay().status_code, 202)
        self.assertTrue(self.place_order().json()["stored"])
        response = self.pay()
        self.assertEqual(response.status_code, 302)
        self.assertIn("order_id=%231001", response["Location"])
        self.assertIn("amount=674.95", response["Location"])

    def test_no_discount_removes_only_cod_charge(self):
        self.post()
        self.place_order()
        self.assertIn("amount=749.95", self.pay()["Location"])

    def test_card_order_and_unknown_store_cannot_pay(self):
        self.assertFalse(self.place_order().json()["stored"])
        self.assertEqual(self.pay().status_code, 404)
        self.post()
        self.place_order(payment_gateway_names=["shopify_payments"])
        self.assertEqual(self.pay().status_code, 409)

    def test_paid_order_is_sent_to_the_app(self):
        self.post()
        self.client.post(
            "/payments/v1/shopify-app/order/",
            json.dumps({"shop": SHOP, "app_url": "https://app.example", "order": {"id": 9, "name": "#1009"}}),
            content_type="application/json", **AUTH,
        )
        session = SimpleNamespace(merchant_key="mk", order_snapshot={"order_id": "#1009", "amount": "2.00"})
        with patch.object(shopify_app_paid.threading, "Thread") as thread:
            self.assertTrue(shopify_app_paid.notify_app_order_paid(session))
        url, _secret, body, gokwik = thread.call_args.kwargs["args"]
        self.assertFalse(gokwik)
        self.assertEqual(url, "https://app.example/api/paid")
        self.assertEqual(body, {"shop": SHOP, "order_id": 9, "amount": "2.00"})
        other = SimpleNamespace(merchant_key="someone-else", order_snapshot={"order_id": "#1009"})
        self.assertFalse(shopify_app_paid.notify_app_order_paid(other))

    @override_settings(GOKWIK_APP_ID="id", GOKWIK_APP_SECRET="sec", GOKWIK_SHOP=SHOP)
    def test_gokwik_cancel_uses_only_that_stores_keys(self):
        with patch.object(shopify_app_paid.requests, "post") as post:
            post.return_value.json.return_value = {"success": True}
            shopify_app_paid._cancel_in_gokwik("other.myshopify.com", 9)
            post.assert_not_called()
            shopify_app_paid._cancel_in_gokwik(SHOP, 9)
        self.assertEqual(post.call_args.kwargs["json"], {"merchant_order_id": "9", "order_status": "Cancelled"})
