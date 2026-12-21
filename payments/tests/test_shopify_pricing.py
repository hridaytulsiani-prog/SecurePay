from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

from payments.models import MerchantInfo, OrderInfo, ShopifyOrderEvent


def _payload(total, shipping, subtotal="500.00"):
    return {
        "name": "#1001", "total_price": total, "subtotal_price": subtotal,
        "shipping_lines": [{"price": shipping}],
        "customer": {"first_name": "Test", "phone": "8888888888", "email": "b@example.com"},
        "shipping_address": {"address1": "Street", "city": "Pune", "zip": "411001"},
    }


@override_settings(SHOPIFY_FLOW_MERCHANT_KEY="mk", SHOPIFY_PREPAID_DISCOUNT_PERCENT="5")
class ShopifyPricingTests(TestCase):
    def setUp(self):
        MerchantInfo.objects.create(
            merchant_key="mk", merchant_salt="salt", merchant_name="Store",
            merchant_email="store@example.com", merchant_phone="9999999999",
            merchant_address="Mumbai", password="x" * 128,
        )

    def _start(self, amount):
        return self.client.get(reverse("shopify-start"), {
            "merchant_key": "mk", "order_id": "#1001", "amount": amount, "waive_fee": "true",
        })

    def _order_amount(self, payload, link_amount):
        ShopifyOrderEvent.objects.create(topic="orders/create", payload=payload)
        self.assertEqual(self._start(link_amount).status_code, 302)
        return OrderInfo.objects.get(merchant_order_id="#1001").order_amount

    def test_shipping_charge_and_discount_come_off(self):
        # 590 - 90 shipping - 5% of 500 products
        self.assertEqual(self._order_amount(_payload("590.00", "90.00"), "590.00"), Decimal("475.00"))

    def test_free_shipping_order_only_gets_discount(self):
        self.assertEqual(self._order_amount(_payload("500.00", "0.00"), "500.00"), Decimal("475.00"))

    def test_edited_link_amount_is_ignored(self):
        self.assertEqual(self._order_amount(_payload("550.00", "50.00"), "1.00"), Decimal("475.00"))

    def test_unknown_order_is_not_charged(self):
        self.assertEqual(self._start("1.00").status_code, 409)

    @override_settings(SHOPIFY_PREPAID_DISCOUNT_PERCENT="")
    def test_rules_off_keeps_old_behaviour(self):
        self.assertEqual(self._order_amount(_payload("550.00", "50.00"), "550.00"), Decimal("500.00"))
