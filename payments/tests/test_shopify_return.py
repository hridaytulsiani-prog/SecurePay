from types import SimpleNamespace

from django.test import TestCase, override_settings

from payments.models import ShopifyOrderEvent
from payments.services.shopify_return import store_products_url


def _session(merchant_key="mk", order_id="#1001"):
    return SimpleNamespace(merchant_key=merchant_key, order_snapshot={"order_id": order_id})


@override_settings(SHOPIFY_FLOW_MERCHANT_KEY="mk")
class ShopifyReturnTests(TestCase):
    def setUp(self):
        ShopifyOrderEvent.objects.create(
            topic="orders/create",
            payload={"name": "#1001", "order_status_url": "https://store.myshopify.com/1/orders/abc?key=x"},
        )

    def test_returns_product_page_without_order_details(self):
        self.assertEqual(store_products_url(_session()), "https://store.myshopify.com/collections/all")

    def test_empty_for_unknown_order_or_other_merchant(self):
        self.assertEqual(store_products_url(_session(order_id="#9999")), "")
        self.assertEqual(store_products_url(_session(merchant_key="other")), "")
